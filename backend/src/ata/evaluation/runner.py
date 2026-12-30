"""Reproducible B0-B5 seeded-defect experiment runner.

Drives the real Phase 1-4 pipeline through the in-process FastAPI app in an
isolated ATA_DATA_DIR, scores each baseline from the same captured evidence,
and writes individual + aggregated results into a fresh experiment bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import resource
import socket
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.config import Settings
from ata.core.config.settings import SAHER_OCCUPIED_PORTS
from ata.evaluation.baselines import BASELINE_IDS, BASELINES, rank_suspects
from ata.evaluation.fixtures import fixture_digest, load_ground_truth, materialize_variant
from ata.evaluation.metrics import aggregate_runs, score_run
from ata.evaluation.results import write_results
from ata.execution.isolation import IsolationBlocked, verify_isolation
from ata.projects import adapters

_REPO_ROOT = Path(__file__).resolve().parents[4]
NODE_BIN = "/opt/ata/node/bin/node"
DEFAULT_OUTPUT = _REPO_ROOT / "data" / "evaluation"
EXECUTION_TIMEOUT_S = 240
POLL_INTERVAL_S = 0.4
MAX_WAIT_S = 300


def _canonical_id(prefix: str, target: str) -> str:
    return prefix + re.sub(r"[^a-z0-9]+", "_", target.lower()).strip("_")


def _port_seed(value: str) -> int:
    """Stable port salt independent of PYTHONHASHSEED."""
    return int.from_bytes(hashlib.sha256(value.encode("utf-8")).digest()[:4], "big")


def _safe_port(seed: int) -> int:
    for offset in range(400):
        port = 19100 + ((seed + offset) % 400)
        if port in SAHER_OCCUPIED_PORTS or port in {8100, 3100}:
            continue
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
    raise RuntimeError("no free non-Saher loopback port for evaluation fixture")


def build_tests(analysis: dict[str, Any], suite: str, *, port: int) -> list[dict[str, Any]]:
    """Build canonical test specs from the analysis snapshot only (no ground truth)."""
    server = {
        "command": [NODE_BIN, "server/app.js"],
        "port": port,
        "ready_timeout_s": 15,
    }
    existing: list[dict[str, Any]] = []
    for tc in analysis.get("test_cases") or []:
        rel = str(tc.get("rel_path") or tc.get("path") or "")
        if not rel.endswith(".js"):
            continue
        existing.append({
            "id": _canonical_id("proj_", rel),
            "name": f"Project test {rel}",
            "kind": "project_test",
            "command": [NODE_BIN, "--test", rel],
            "timeout_s": 45,
        })
    source_informed: list[dict[str, Any]] = []
    for surface in analysis.get("surfaces") or []:
        path = str(surface.get("path") or "")
        if surface.get("kind") == "api_endpoint":
            method = str(surface.get("method") or "GET").upper()
            if method == "USE":
                continue
            target = {"method": method, "path": path}
            source_informed.append({
                "id": _canonical_id("api_", f"{method}_{path}"),
                "name": f"API probe {method} {path}",
                "kind": "api_probe",
                "target": target,
                "base_port": port,
                "server": server,
                "timeout_s": 15,
            })
        elif surface.get("kind") == "route":
            url_path = "/users" if "/users" in path else "/projects" if "/projects" in path else "/"
            source_informed.append({
                "id": _canonical_id("browser_", url_path),
                "name": f"Browser flow {url_path}",
                "kind": "browser_flow",
                "target": {"path": url_path, "url": f"http://127.0.0.1:{port}{url_path}"},
                "server": server,
                "wait_ms": 350,
                "timeout_s": 45,
            })
    dedupe: dict[str, dict[str, Any]] = {}
    for t in existing + source_informed:
        dedupe.setdefault(t["id"], t)
    if suite == "existing":
        chosen = existing
    elif suite == "source_informed":
        chosen = source_informed
    elif suite == "full":
        chosen = list(dedupe.values())
    else:
        raise ValueError(f"unknown suite: {suite}")
    return sorted(chosen, key=lambda t: t["id"])


def _wait_for_execution(client: TestClient, execution_id: str, *, max_wait_s: float = MAX_WAIT_S) -> dict[str, Any]:
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        r = client.get(f"/api/executions/{execution_id}")
        if r.status_code != 200:
            return {"status": "error", "error": f"GET execution returned {r.status_code}"}
        execution = r.json()["execution"]
        if execution.get("status") in {"passed", "failed", "cancelled", "blocked", "timeout"}:
            return execution
        time.sleep(POLL_INTERVAL_S)
    return {"status": "timeout", "error": f"execution did not finish within {max_wait_s}s"}


def _artifact_size(runs_dir: Path, execution_id: str) -> int:
    art = runs_dir / execution_id / "artifacts"
    if not art.is_dir():
        return 0
    return sum(p.stat().st_size for p in art.rglob("*") if p.is_file())


class ExperimentRunner:
    def __init__(
        self,
        *,
        output_dir: Path | str = DEFAULT_OUTPUT,
        ground_truth_path: Path | None = None,
        repeats: int = 3,
        defect_ids: list[str] | None = None,
        baseline_ids: list[str] | None = None,
        experiment_id: str | None = None,
    ) -> None:
        if repeats < 1:
            raise ValueError("repeats must be >= 1")
        self.gt = load_ground_truth(ground_truth_path) if ground_truth_path else load_ground_truth()
        self.repeats = repeats
        self.baseline_ids = list(baseline_ids or BASELINE_IDS)
        if any(b not in BASELINES for b in self.baseline_ids):
            raise ValueError("unknown baseline id")
        selected = set(defect_ids or [d["id"] for d in self.gt["defects"]])
        self.defects = [d for d in self.gt["defects"] if d["id"] in selected]
        if not self.defects:
            raise ValueError("no defects selected")
        self.experiment_id = experiment_id or f"exp_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:8]}"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", self.experiment_id):
            raise ValueError("experiment_id must be a safe single path component")
        self.output_root = Path(output_dir).resolve()
        self.bundle_dir = self.output_root / self.experiment_id
        self.variant_root = self.output_root / "_variants" / self.experiment_id
        self.data_dir = self.output_root / "_state" / self.experiment_id
        self.runs_dir = self.data_dir / "runs"

    def _manifest(self, isolation: Any, regression: dict[str, Any], variant_digests: dict[str, str]) -> dict[str, Any]:
        gt_public = {k: v for k, v in self.gt.items() if not k.startswith("_")}
        return {
            "experiment_id": self.experiment_id,
            "created_at": datetime.now(UTC).isoformat(),
            "fixture_id": self.gt["fixture_id"],
            "ground_truth_sha256": hashlib.sha256(Path(self.gt["_ground_truth_path"]).read_bytes()).hexdigest(),
            "ground_truth": gt_public,
            "baseline_definitions": {bid: BASELINES[bid] for bid in BASELINE_IDS},
            "baseline_ids": self.baseline_ids,
            "repeats": self.repeats,
            "selected_defects": [d["id"] for d in self.defects],
            "variant_digests": variant_digests,
            "regression_verification": regression,
            "environment": {
                "python": platform.python_version(),
                "node": "pinned sandbox node (/opt/ata/node/bin/node)",
                "os": platform.platform(),
                "isolation": isolation.details,
                "seed": 0,
                "external_services": "none; loopback-only ephemeral ports",
                "data_dir": str(self.data_dir),
            },
        }

    def run(self) -> dict[str, Any]:
        settings = Settings(data_dir=self.data_dir)
        try:
            mern = adapters.get_registry().get("mern")
            bindings = tuple(getattr(getattr(mern, "metadata", None), "runtime_bindings", ()) or ()) if mern else ()
            isolation = verify_isolation(settings, runtime_bindings=bindings)
        except IsolationBlocked as exc:
            raise RuntimeError(f"verified isolation unavailable; refusing to run evaluation: {exc}") from exc
        if self.bundle_dir.exists():
            raise RuntimeError(f"experiment bundle already exists: {self.bundle_dir}")
        settings.runs_dir.mkdir(parents=True, exist_ok=True)
        self.bundle_dir.mkdir(parents=True, exist_ok=True)
        # One isolated materialized variant per (defect, repeat): repeated runs
        # never reuse a connected project path.
        variants: dict[tuple[str, int], Path] = {}
        digests: dict[str, str] = {}
        base = self._clean_base_path()
        for defect in self.defects:
            did = defect["id"]
            for repeat in range(1, self.repeats + 1):
                path = materialize_variant(
                    defect, self.variant_root / did / f"r{repeat}", base_path=base
                )
                variants[(did, repeat)] = path
                digests.setdefault(did, fixture_digest(path))
        os.environ["ATA_DATA_DIR"] = str(self.data_dir)
        os.environ["ATA_ALLOWED_PROJECT_ROOTS"] = ",".join(dict.fromkeys([
            str(Path.home()),
            str(self.output_root),
            str(self._clean_base_path()),
        ]))
        runs: list[dict[str, Any]] = []
        with TestClient(create_app()) as client:
            regression = self._verify_clean_base(client, self._clean_base_path())
            manifest = self._manifest(isolation, regression, digests)
            # Each (defect, repeat) connects and analyzes once; suites cache their
            # captured execution so baseline ablations rank identical evidence.
            project_cache: dict[tuple[str, int], dict[str, Any]] = {}
            exec_cache: dict[tuple[str, int, str], dict[str, Any]] = {}
            for defect in self.defects:
                did = defect["id"]
                for repeat in range(1, self.repeats + 1):
                    pkey = (did, repeat)
                    if pkey not in project_cache:
                        project_cache[pkey] = self._prepare_project(client, variants[pkey], did, repeat)
                    prepared = project_cache[pkey]
                    for bid in self.baseline_ids:
                        suite = BASELINES[bid]["test_suite"]
                        ekey = (did, repeat, suite)
                        if ekey not in exec_cache:
                            if prepared["status"] != "ok":
                                exec_cache[ekey] = prepared
                            else:
                                exec_cache[ekey] = self._capture_execution(
                                    client, defect, prepared["project_id"], prepared["analysis"],
                                    suite, repeat, analysis_time_s=prepared["analysis_time_s"],
                                )
                        cap = exec_cache[ekey]
                        predictions = rank_suspects(bid, cap["localization"], cap["evidence"])
                        metrics = score_run(
                            defect=defect,
                            predictions=predictions,
                            executed_tests=cap["executed_tests"],
                            expected_failing_tests=defect["expected_failing_tests"],
                            evidence=cap["evidence"],
                            analysis=prepared.get("analysis") or cap["analysis"],
                            regression_passed=regression["passed"],
                            localization_status=(cap["localization"].get("run") or {}).get("status", "missing"),
                        )
                        metrics.update({
                            "wall_time_s": cap["wall_time_s"],
                            "analysis_time_s": cap["analysis_time_s"],
                            "execution_time_s": cap["execution_time_s"],
                            "localization_time_s": cap["localization_time_s"],
                            "peak_rss_kb": cap["peak_rss_kb"],
                            "artifact_size_bytes": cap["artifact_size_bytes"],
                        })
                        record = {
                            "experiment_id": self.experiment_id,
                            "repeat": repeat,
                            "defect_id": did,
                            "defect_name": defect["name"],
                            "defect_category": defect["category"],
                            "ground_truth_file": defect["file"],
                            "ground_truth_symbol": defect["symbol"],
                            "baseline_id": bid,
                            "baseline_name": BASELINES[bid]["name"],
                            "test_suite": suite,
                            "evidence_scope": BASELINES[bid]["evidence_scope"],
                            "variant_digest": digests[did],
                            "project_id": cap["project_id"],
                            "execution_id": cap["execution_id"],
                            "status": cap["status"],
                            "incomplete_reason": cap.get("incomplete_reason"),
                            "metrics": metrics,
                            "predictions": predictions,
                        }
                        runs.append(record)
                        self._append_run(record)
                        print(
                            f"[{self.experiment_id}] {did} {bid} r{repeat}: "
                            f"status={record['status']} detected={int(metrics['detected'])} "
                            f"top1={int(metrics['symbol_top1'])} mrr={metrics['mrr']:.2f} "
                            f"wall={metrics['wall_time_s']:.1f}s",
                            flush=True,
                        )
            gt_for_agg = {
                **self.gt,
                "defects": self.defects,
                "baseline_ids": self.baseline_ids,
                "baseline_definitions": manifest["baseline_definitions"],
            }
            aggregated = aggregate_runs(runs, ground_truth=gt_for_agg)
            paths = write_results(self.bundle_dir, runs, aggregated, manifest)
            return {"experiment_id": self.experiment_id, "bundle_dir": str(self.bundle_dir), "runs": len(runs), "outputs": paths, "aggregated": aggregated}

    def _clean_base_path(self) -> Path:
        return Path(self.gt["_base_path"])

    def _append_run(self, record: dict[str, Any]) -> None:
        with (self.bundle_dir / "runs.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _verify_clean_base(self, client: TestClient, base_path: Path) -> dict[str, Any]:
        started = time.monotonic()
        project = client.post("/api/projects", json={"root_path": str(base_path), "name": "eval-clean-base"}).json()["project"]
        analysis = client.post(f"/api/projects/{project['id']}/analyze").json()["analysis"]
        tests = build_tests(analysis, "existing", port=_safe_port(399))
        r = client.post("/api/executions", json={
            "project_id": project["id"],
            "timeout_s": 90,
            "inline_tests": tests,
        })
        if r.status_code != 200:
            return {"passed": False, "reason": f"submit returned {r.status_code}: {r.text[:400]}"}
        eid = r.json()["execution"]["id"]
        execution = _wait_for_execution(client, eid, max_wait_s=120)
        passed = execution.get("status") == "passed" and execution.get("summary", {}).get("original_project_unchanged") is True
        return {
            "passed": passed,
            "execution_id": eid,
            "status": execution.get("status"),
            "wall_time_s": round(time.monotonic() - started, 3),
            "reason": None if passed else f"clean base regression failed: {execution.get('status')}",
        }

    def _prepare_project(self, client: TestClient, variant: Path, defect_id: str, repeat: int) -> dict[str, Any]:
        started = time.monotonic()
        p = client.post("/api/projects", json={
            "root_path": str(variant),
            "name": f"eval-{defect_id}-r{repeat}",
        })
        if p.status_code != 200:
            return self._incomplete(f"project submit {p.status_code}: {p.text[:300]}")
        project_id = p.json()["project"]["id"]
        ar = client.post(f"/api/projects/{project_id}/analyze")
        if ar.status_code != 200:
            return self._incomplete(f"analyze {ar.status_code}: {ar.text[:300]}")
        return {
            "status": "ok",
            "project_id": project_id,
            "analysis": ar.json()["analysis"],
            "analysis_time_s": round(time.monotonic() - started, 3),
        }

    def _capture_execution(
        self,
        client: TestClient,
        defect: dict[str, Any],
        project_id: str,
        analysis: dict[str, Any],
        suite: str,
        repeat: int,
        *,
        analysis_time_s: float = 0.0,
    ) -> dict[str, Any]:
        started = time.monotonic()
        port = _safe_port(_port_seed(f"{defect['id']}:{suite}:{repeat}:{self.experiment_id}") % 400)
        tests = build_tests(analysis, suite, port=port)
        e0 = time.monotonic()
        er = client.post("/api/executions", json={
            "project_id": project_id,
            "timeout_s": EXECUTION_TIMEOUT_S,
            "inline_tests": tests,
        })
        if er.status_code != 200:
            return self._incomplete(f"execution submit {er.status_code}: {er.text[:300]}")
        execution_id = er.json()["execution"]["id"]
        execution = _wait_for_execution(client, execution_id)
        execution_time = time.monotonic() - e0
        summary = execution.get("summary") or {}
        if execution.get("status") not in {"passed", "failed"}:
            return self._incomplete(f"execution status {execution.get('status')}: {execution.get('error')}")
        if summary.get("original_project_unchanged") is not True:
            return self._incomplete("original_project_unchanged is not true")
        l0 = time.monotonic()
        ev = client.get(f"/api/executions/{execution_id}/evidence")
        loc = client.get(f"/api/executions/{execution_id}/localization")
        localization_time = time.monotonic() - l0
        if ev.status_code != 200 or loc.status_code != 200:
            return self._incomplete(f"evidence/localization fetch failed: {ev.status_code}/{loc.status_code}")
        evidence = ev.json().get("items") or []
        localization = loc.json().get("localization") or {"run": {"status": "missing"}, "suspects": [], "correlations": []}
        results = summary.get("results") or []
        executed_tests = {str(r.get("test_id")): str(r.get("status")) for r in results if r.get("test_id")}
        status = "ok" if executed_tests and (localization.get("run") or {}).get("status") == "ok" else "incomplete"
        return {
            "status": status,
            "incomplete_reason": None if status == "ok" else "missing executed tests or localization run",
            "project_id": project_id,
            "execution_id": execution_id,
            "analysis": analysis,
            "evidence": evidence,
            "localization": localization,
            "executed_tests": executed_tests,
            "wall_time_s": round(time.monotonic() - started, 3),
            "analysis_time_s": round(analysis_time_s, 3),
            "execution_time_s": round(execution_time, 3),
            "localization_time_s": round(localization_time, 3),
            "peak_rss_kb": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
            "artifact_size_bytes": _artifact_size(self.runs_dir, execution_id),
        }

    def _incomplete(self, reason: str) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "status": "incomplete",
            "incomplete_reason": reason,
            "project_id": None,
            "execution_id": None,
            "analysis": {},
            "evidence": [],
            "localization": {"run": {"status": "missing"}, "suspects": [], "correlations": []},
            "executed_tests": {},
            "wall_time_s": 0.0,
            "analysis_time_s": 0.0,
            "execution_time_s": 0.0,
            "localization_time_s": 0.0,
            "peak_rss_kb": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
            "artifact_size_bytes": 0,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 5 seeded-defect evaluation (B0-B5)")
    parser.add_argument("--repeats", type=int, default=3, help="repetitions per (defect, baseline) [default: 3]")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="output root for results and materialized variants")
    parser.add_argument("--ground-truth", default=None, help="path to ground_truth.json")
    parser.add_argument("--defects", default=None, help="comma-separated defect ids (default: all)")
    parser.add_argument("--baselines", default=None, help="comma-separated baseline ids (default: B0-B5)")
    parser.add_argument("--experiment-id", default=None, help="explicit experiment id")
    args = parser.parse_args(argv)
    runner = ExperimentRunner(
        output_dir=args.output,
        ground_truth_path=Path(args.ground_truth) if args.ground_truth else None,
        repeats=args.repeats,
        defect_ids=args.defects.split(",") if args.defects else None,
        baseline_ids=args.baselines.split(",") if args.baselines else None,
        experiment_id=args.experiment_id,
    )
    try:
        result = runner.run()
    except (IsolationBlocked, RuntimeError) as exc:
        print(f"EVALUATION BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(f"Evaluation complete: {result['experiment_id']} ({result['runs']} runs)")
    print(f"Bundle: {result['bundle_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
