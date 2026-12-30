"""Deterministic correlation + evidence-weighted/Ochiai localization (Phase 3)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from ata.core.db import db_session
from ata.core.logging.redaction import redact_event_dict, redact_multiline
from ata.correlation.source_map import (
    load_analysis_snapshot,
    map_frame_to_source,
    map_http_to_surface,
)

# Fixed, versioned defaults (docs/analysis-and-inference.md).
WEIGHTS = {
    "stack_signal": 0.35,
    "handler_match": 0.25,
    "runtime_exception": 0.15,
    "network_api_link": 0.10,
    "console_link": 0.10,
    "frequency": 0.05,
}
ALPHA_DEFAULT = 0.5
MAX_FRAME_DEPTH = 12
SNIPPET_RADIUS = 3
MAX_SNIPPET_LINES = 9


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _safe_float(v: float) -> float:
    return float(max(0.0, min(1.0, v)))


def _norm_path(path: str | None) -> str:
    s = (path or "").replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _event_path(payload: dict[str, Any]) -> str | None:
    for key in ("path", "url_path"):
        if payload.get(key):
            return str(payload[key])
    url = payload.get("url")
    return urlparse(str(url)).path if url else None


def _evidence_refs(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in evidence:
        out.append({
            "evidence_id": e.get("id"),
            "kind": e.get("kind"),
            "source": e.get("source"),
            "severity": e.get("severity"),
            "test_id": e.get("test_id"),
            "correlation_id": e.get("correlation_id"),
            "message": redact_multiline(str(e.get("message") or ""))[:240],
        })
    return out


class LocalizationService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def compute_for_execution(self, execution_id: str, *, alpha: float = ALPHA_DEFAULT, force: bool = False) -> dict[str, Any]:
        alpha = _safe_float(alpha)
        with db_session(self.db_path) as conn:
            execution = conn.execute("SELECT * FROM executions WHERE id=?", (execution_id,)).fetchone()
            if not execution:
                raise KeyError(execution_id)
            existing = conn.execute("SELECT id FROM localization_runs WHERE execution_id=?", (execution_id,)).fetchone()
            if existing and not force:
                return self._get_with_conn(conn, execution_id) or self._empty(execution_id, alpha)
            project_id = execution["project_id"]
            # pick latest analysis snapshot for the project (deterministic for current DB state)
            profile = None
            if project_id:
                profile = conn.execute(
                    "SELECT id FROM project_profiles WHERE project_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (project_id,),
                ).fetchone()
            profile_id = profile["id"] if profile else None
            snapshot = load_analysis_snapshot(self.db_path, project_id, profile_id, conn=conn) if project_id and profile_id else None
            evidence_rows = conn.execute(
                "SELECT * FROM evidence WHERE execution_id=? ORDER BY ts ASC, rowid ASC", (execution_id,)
            ).fetchall()
            evidence = [self._row_evidence(r) for r in evidence_rows]

            if existing:
                conn.execute("DELETE FROM correlations WHERE execution_id=?", (execution_id,))
                conn.execute("DELETE FROM suspects WHERE execution_id=?", (execution_id,))
                conn.execute("DELETE FROM localization_runs WHERE execution_id=?", (execution_id,))

            run_id = _id("lzr")
            now = _now()
            conn.execute(
                """INSERT INTO localization_runs(id,execution_id,project_id,profile_id,status,alpha,config_json,summary_json,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (run_id, execution_id, project_id, profile_id, "ok", alpha, _json({"weights": WEIGHTS, "alpha": alpha, "formula": "combined=alpha*ochiai_norm+(1-alpha)*evidence"}), _json({}), now),
            )

            if not snapshot:
                summary = {"status": "no_source_index", "evidence_count": len(evidence), "suspect_count": 0, "note": "No Phase 1 analysis snapshot available; localization requires source index."}
                conn.execute("UPDATE localization_runs SET summary_json=?, status=? WHERE id=?", (_json(summary), "no_source_index", run_id))
                return self._get_with_conn(conn, execution_id) or self._empty(execution_id, alpha)

            correlations = self._correlate(snapshot, evidence, execution_id)
            for c in correlations:
                conn.execute(
                    """INSERT INTO correlations(id,execution_id,evidence_id,kind,confidence,summary,source_file_id,symbol_id,surface_id,payload_json,created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (c["id"], execution_id, c.get("evidence_id"), c["kind"], float(c.get("confidence_score", 0.0)), redact_multiline(c.get("summary", ""))[:240], c.get("source_file_id"), c.get("symbol_id"), c.get("surface_id"), _json(c.get("payload", {})), now),
                )

            suspects = self._score(snapshot, evidence, correlations, alpha=alpha)
            for s in suspects:
                conn.execute(
                    """INSERT INTO suspects(id,localization_run_id,execution_id,rank,score,score_components_json,file_path,line_start,line_end,symbol_id,symbol_name,explanation_text,confidence,evidence_links_json,baseline_scores_json,payload_json)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (s["id"], run_id, execution_id, s["rank"], s["score"], _json(s["score_components"]), s["file_path"], s.get("line_start"), s.get("line_end"), s.get("symbol_id"), s.get("symbol_name"), redact_multiline(s["explanation_text"]), s.get("confidence", "low"), _json(s.get("evidence_links", [])), _json(s.get("baseline_scores", {})), _json(s.get("payload", {}))),
                )

            summary = {
                "status": "ok",
                "execution_id": execution_id,
                "project_id": project_id,
                "profile_id": profile_id,
                "evidence_count": len(evidence),
                "correlation_count": len(correlations),
                "suspect_count": len(suspects),
                "alpha": alpha,
                "weights": WEIGHTS,
            }
            conn.execute("UPDATE localization_runs SET summary_json=? WHERE id=?", (_json(summary), run_id))
            return self._get_with_conn(conn, execution_id) or self._empty(execution_id, alpha)

    def get_for_execution(self, execution_id: str) -> dict[str, Any] | None:
        with db_session(self.db_path) as conn:
            return self._get_with_conn(conn, execution_id)

    def _get_with_conn(self, conn: Any, execution_id: str) -> dict[str, Any] | None:
        run = conn.execute("SELECT * FROM localization_runs WHERE execution_id=?", (execution_id,)).fetchone()
        if not run:
            return None
        suspects = [self._row_suspect(r) for r in conn.execute(
            "SELECT * FROM suspects WHERE execution_id=? ORDER BY rank ASC, score DESC", (execution_id,)
        ).fetchall()]
        correlations = [self._row_corr(r) for r in conn.execute(
            "SELECT * FROM correlations WHERE execution_id=? ORDER BY created_at ASC, rowid ASC", (execution_id,)
        ).fetchall()]
        return {
            "execution_id": execution_id,
            "run": {
                "id": run["id"],
                "status": run["status"],
                "alpha": run["alpha"],
                "profile_id": run["profile_id"],
                "created_at": run["created_at"],
                "config": json.loads(run["config_json"] or "{}"),
                "summary": json.loads(run["summary_json"] or "{}"),
            },
            "suspects": suspects,
            "correlations": correlations,
        }

    def list_correlations_for_evidence(self, execution_id: str) -> dict[str, list[dict[str, Any]]]:
        data = self.get_for_execution(execution_id)
        out: dict[str, list[dict[str, Any]]] = {}
        if not data:
            return out
        for c in data.get("correlations", []):
            eid = c.get("evidence_id")
            if not eid:
                continue
            out.setdefault(eid, []).append(c)
        return out

    # ---- internals ----

    def _correlate(self, snapshot: dict[str, Any], evidence: list[dict[str, Any]], execution_id: str) -> list[dict[str, Any]]:
        corrs: list[dict[str, Any]] = []
        # index http exchanges by test for browser/api linking
        http_by_test: dict[str, list[dict[str, Any]]] = {}
        for e in evidence:
            if e.get("kind") == "http_exchange":
                http_by_test.setdefault(e.get("test_id") or "__none__", []).append(e)

        for e in evidence:
            frames = e.get("frames") or []
            # stack/frame -> symbol
            for depth, frame in enumerate(frames[:MAX_FRAME_DEPTH]):
                m = map_frame_to_source(frame, snapshot)
                if m.get("status") not in {"mapped", "ambiguous"}:
                    continue
                conf = 0.95 if m.get("confidence") == "high" else 0.7 if m.get("confidence") == "medium" else 0.45
                conf = max(0.2, conf - (depth * 0.05))
                corrs.append({
                    "id": _id("cor"),
                    "evidence_id": e["id"],
                    "kind": "stack_frame_to_symbol",
                    "confidence_score": conf,
                    "confidence": m.get("confidence", "low"),
                    "summary": f"Stack frame mapped to {_norm_path(m.get('file_path'))}:{m.get('line') or '?'} ({m.get('resolution')})",
                    "source_file_id": m.get("source_file_id"),
                    "symbol_id": m.get("symbol_id"),
                    "surface_id": None,
                    "payload": {"frame": frame, "mapping": _safe_payload(m), "depth": depth, "test_id": e.get("test_id")},
                })
                if depth == 0 and m.get("status") == "mapped":
                    # mark top in-project frame explicitly
                    corrs[-1]["payload"]["top_in_project_frame"] = True

            # HTTP evidence -> endpoint surface
            if e.get("kind") == "http_exchange":
                payload = e.get("payload") or {}
                m = map_http_to_surface(payload.get("method"), _event_path(payload), snapshot)
                if m.get("status") == "mapped":
                    corrs.append({
                        "id": _id("cor"),
                        "evidence_id": e["id"],
                        "kind": "http_to_endpoint_handler",
                        "confidence_score": 0.95 if m.get("confidence") == "high" else 0.7,
                        "confidence": m.get("confidence", "medium"),
                        "summary": f"HTTP {m.get('method') or payload.get('method','')} {m.get('route_path')} mapped to handler {m.get('symbol_name') or '<unknown>'}",
                        "source_file_id": m.get("source_file_id"),
                        "symbol_id": m.get("symbol_id"),
                        "surface_id": m.get("surface_id"),
                        "payload": {"http": {"method": payload.get("method"), "path": payload.get("path"), "status_code": payload.get("status_code")}, "mapping": _safe_payload(m), "test_id": e.get("test_id")},
                    })

            # browser network/console -> api endpoint correlation by same test/path
            if e.get("source") == "browser" and e.get("kind") in {"console_error", "page_error", "network_request", "network_response", "artifact"}:
                test_http = http_by_test.get(e.get("test_id") or "__none__", [])
                p = e.get("payload") or {}
                path = _event_path(p)
                if path and test_http:
                    for he in test_http:
                        hp = _event_path(he.get("payload") or {})
                        if hp and _norm_path(str(hp)) == _norm_path(str(path)):
                            corrs.append({
                                "id": _id("cor"),
                                "evidence_id": e["id"],
                                "kind": "browser_to_api_evidence",
                                "confidence_score": 0.8,
                                "confidence": "medium",
                                "summary": f"Browser evidence linked to API exchange on {hp} (same test/path)",
                                "source_file_id": None,
                                "symbol_id": None,
                                "surface_id": None,
                                "payload": {"linked_evidence_id": he["id"], "path": hp, "test_id": e.get("test_id")},
                            })
                            break

        # route->handler correlation from snapshot surfaces (static, useful context)
        for surface in snapshot.get("surfaces", []):
            if surface.get("kind") != "api_endpoint" or not surface.get("source_file_id"):
                continue
            corrs.append({
                "id": _id("cor"),
                "evidence_id": None,
                "kind": "route_to_handler",
                "confidence_score": 0.99 if surface.get("symbol_id") else 0.6,
                "confidence": "high" if surface.get("symbol_id") else "medium",
                "summary": f"Route {surface.get('method','')} {surface.get('path','')} maps to handler {surface.get('name') or '<unknown>'}",
                "source_file_id": surface.get("source_file_id"),
                "symbol_id": surface.get("symbol_id"),
                "surface_id": surface.get("id"),
                "payload": {"method": surface.get("method"), "path": surface.get("path"), "handler": surface.get("name")},
            })
        # dedupe identical correlations
        deduped: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for c in corrs:
            k = (c.get("evidence_id"), c.get("kind"), c.get("source_file_id"), c.get("symbol_id"), c.get("surface_id"), json.dumps(c.get("payload", {}), sort_keys=True))
            if k in seen:
                continue
            seen.add(k)
            deduped.append(c)
        return deduped

    def _score(self, snapshot: dict[str, Any], evidence: list[dict[str, Any]], correlations: list[dict[str, Any]], *, alpha: float) -> list[dict[str, Any]]:
        tests = self._test_outcomes(evidence)
        total_failed = sum(1 for t in tests.values() if t["status"] == "failed")
        # candidate key -> agg
        agg: dict[str, dict[str, Any]] = {}

        def ensure_candidate(key: str, *, file_path: str, line_start: int | None, line_end: int | None, symbol_id: str | None, symbol_name: str | None) -> dict[str, Any]:
            if key not in agg:
                agg[key] = {
                    "file_path": file_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "symbol_id": symbol_id,
                    "symbol_name": symbol_name,
                    "evidence_ids": set(),
                    "correlation_ids": set(),
                    "failed_tests": set(),
                    "passed_tests": set(),
                    "stack_signal": 0.0,
                    "handler_match": 0.0,
                    "runtime_exception": 0.0,
                    "network_api_link": 0.0,
                    "browser_network_api_link": 0.0,
                    "console_link": 0.0,
                    "frequency": 0.0,
                    "reasons": [],
                    "confidence_hints": [],
                }
            return agg[key]

        # build symbol lookup
        files_by_id = snapshot.get("files_by_id", {})
        symbols_by_id = snapshot.get("symbols_by_id", {})

        for c in correlations:
            file_path = None
            line_start = None
            line_end = None
            symbol_name = None
            symbol_id = c.get("symbol_id")
            if symbol_id and symbol_id in symbols_by_id:
                sym = symbols_by_id[symbol_id]
                sf = files_by_id.get(sym["source_file_id"])
                file_path = (sf or {}).get("rel_path")
                line_start = sym.get("start_line")
                line_end = sym.get("end_line")
                symbol_name = sym.get("name")
            elif c.get("source_file_id") and c["source_file_id"] in files_by_id:
                sf = files_by_id[c["source_file_id"]]
                file_path = sf.get("rel_path")
                mapping = (c.get("payload") or {}).get("mapping") or {}
                line_start = mapping.get("line_start") or mapping.get("line")
                line_end = mapping.get("line_end") or mapping.get("line")
                symbol_name = mapping.get("symbol_name")
            if not file_path:
                continue
            key = symbol_id or f"file:{file_path}:{line_start or 0}:{line_end or 0}"
            a = ensure_candidate(key, file_path=file_path, line_start=line_start, line_end=line_end, symbol_id=symbol_id, symbol_name=symbol_name)
            if c.get("evidence_id"):
                a["evidence_ids"].add(c["evidence_id"])
            a["correlation_ids"].add(c["id"])
            payload = c.get("payload") or {}
            test_id = payload.get("test_id")
            if test_id and test_id in tests:
                (a["failed_tests"] if tests[test_id]["status"] == "failed" else a["passed_tests"]).add(test_id)
            kind = c.get("kind")
            conf = float(c.get("confidence_score") or 0.0)
            if kind == "stack_frame_to_symbol":
                depth = int(payload.get("depth") or 0)
                signal = max(0.0, 1.0 - (depth * 0.12)) * conf
                if payload.get("top_in_project_frame"):
                    signal = max(signal, 0.95 * conf)
                    a["reasons"].append("top in-project stack frame in failing evidence")
                a["stack_signal"] = max(a["stack_signal"], _safe_float(signal))
                a["reasons"].append(f"stack frame matched ({c.get('confidence', 'low')} confidence)")
            elif kind == "http_to_endpoint_handler":
                a["handler_match"] = max(a["handler_match"], _safe_float(conf))
                a["network_api_link"] = max(a["network_api_link"], _safe_float(conf * 0.9))
                a["reasons"].append("HTTP request mapped to route handler")
            elif kind == "browser_to_api_evidence":
                a["network_api_link"] = max(a["network_api_link"], _safe_float(conf))
                a["browser_network_api_link"] = max(a["browser_network_api_link"], _safe_float(conf))
                a["reasons"].append("browser error linked to API exchange")
            elif kind == "route_to_handler":
                # static context only; small weight unless also implicated
                a["handler_match"] = max(a["handler_match"], _safe_float(conf * 0.4))
            a["confidence_hints"].append(c.get("confidence", "low"))

        # runtime/console/frequency from evidence directly when mapped by correlations
        ev_by_id = {e["id"]: e for e in evidence}
        for a in agg.values():
            linked = [ev_by_id[eid] for eid in a["evidence_ids"] if eid in ev_by_id]
            if any(e.get("source") == "backend" and e.get("severity") in {"ERROR", "CRITICAL"} for e in linked):
                a["runtime_exception"] = max(a["runtime_exception"], 1.0)
                a["reasons"].append("backend runtime error evidence linked")
            if any(e.get("source") == "browser" and e.get("kind") in {"console_error", "page_error"} for e in linked):
                a["console_link"] = max(a["console_link"], 1.0)
                a["reasons"].append("browser console/page error linked")
            # frequency: failing tests implicating this suspect / total failing tests
            failed = len(a["failed_tests"])
            if total_failed > 0:
                a["frequency"] = _safe_float(failed / total_failed)
            elif failed > 0:
                a["frequency"] = 1.0

        suspects: list[dict[str, Any]] = []
        for key, a in agg.items():
            failed = len(a["failed_tests"])
            passed = len(a["passed_tests"])
            ochiai = 0.0
            denom = math.sqrt(total_failed * (failed + passed)) if total_failed > 0 else 0.0
            if denom > 0:
                ochiai = failed / denom
            evidence_score = sum(WEIGHTS[k] * _safe_float(a[k]) for k in WEIGHTS)
            suspects.append({
                "key": key,
                "file_path": a["file_path"],
                "line_start": a["line_start"],
                "line_end": a["line_end"],
                "symbol_id": a["symbol_id"],
                "symbol_name": a["symbol_name"],
                "ochiai": _safe_float(ochiai),
                "evidence_score": _safe_float(evidence_score),
                "failed": failed,
                "passed": passed,
                "total_failed": total_failed,
                "evidence_links": sorted(a["evidence_ids"]),
                "correlation_ids": sorted(a["correlation_ids"]),
                "browser_network_api_link": a["browser_network_api_link"],
                "components_raw": {k: _safe_float(a[k]) for k in WEIGHTS},
                "reasons": list(dict.fromkeys(a["reasons"]))[:8],
            })

        # normalize ochiai across suspects for combined score
        max_ochiai = max((s["ochiai"] for s in suspects), default=0.0)
        for s in suspects:
            s["ochiai_norm"] = (s["ochiai"] / max_ochiai) if max_ochiai > 0 else 0.0
            s["combined"] = _safe_float(alpha * s["ochiai_norm"] + (1.0 - alpha) * s["evidence_score"])
            s["baseline_scores"] = self._baseline_scores(s, total_failed)

        # deterministic ranking
        suspects.sort(key=lambda s: (
            -s["combined"],
            -s["components_raw"]["stack_signal"],
            -s["failed"],
            -(1.0 if s["symbol_id"] else 0.0),
            s["file_path"],
            s["line_start"] or 10**9,
            s["symbol_name"] or "",
            s["key"],
        ))

        out: list[dict[str, Any]] = []
        for i, s in enumerate(suspects, start=1):
            explanation = self._explanation(s, alpha=alpha)
            confidence = "high" if s["components_raw"]["stack_signal"] >= 0.8 or s["components_raw"]["handler_match"] >= 0.9 else ("medium" if s["combined"] >= 0.35 else "low")
            out.append({
                "id": _id("susp"),
                "rank": i,
                "score": s["combined"],
                "score_components": {
                    "ochiai": s["ochiai"],
                    "ochiai_norm": s["ochiai_norm"],
                    "evidence": s["evidence_score"],
                    "combined": s["combined"],
                    "alpha": alpha,
                    "weights": WEIGHTS,
                    "signals": s["components_raw"],
                    "failed_implicated": s["failed"],
                    "passed_implicated": s["passed"],
                    "total_failed": s["total_failed"],
                },
                "file_path": s["file_path"],
                "line_start": s["line_start"],
                "line_end": s["line_end"],
                "symbol_id": s["symbol_id"],
                "symbol_name": s["symbol_name"],
                "explanation_text": explanation,
                "confidence": confidence,
                "evidence_links": s["evidence_links"],
                "baseline_scores": s["baseline_scores"],
                "payload": {"correlation_ids": s["correlation_ids"], "reasons": s["reasons"]},
            })
        return out

    def _baseline_scores(self, s: dict[str, Any], total_failed: int) -> dict[str, Any]:
        sig = s["components_raw"]
        # B1 browser-only evidence: console + browser-linked network signal only.
        b1 = _safe_float(0.7 * sig["console_link"] + 0.3 * s.get("browser_network_api_link", 0.0))
        # B2 stack/runtime only.
        b2 = _safe_float(0.75 * sig["stack_signal"] + 0.25 * sig["runtime_exception"])
        # B3 Ochiai only (normalized later relative to itself in isolation; here absolute ochiai).
        b3 = _safe_float(s["ochiai"])
        # B5 combined (project default) same as combined.
        b5 = _safe_float(s["combined"])
        return {
            "B1_browser_only": b1,
            "B2_stack_runtime_only": b2,
            "B3_ochiai_only": b3,
            "B5_combined": b5,
            "notes": "Baselines are deterministic per execution; B3 uses evidence-based participation (stack-frame/test implication), no coverage instrumentation.",
        }

    def _explanation(self, s: dict[str, Any], *, alpha: float) -> str:
        where = _norm_path(s["file_path"])
        sym = s["symbol_name"] or "<file-level>"
        lines = f"{s['line_start']}-{s['line_end']}" if s.get("line_start") else "?"
        reasons = "; ".join(s["reasons"]) if s["reasons"] else "limited evidence"
        return (
            f"Observed evidence links failing execution behavior to {where}:{lines} ({sym}). "
            f"Inference: ranked by combined score {s['combined']:.3f} = {alpha:.2f}*Ochiai_norm({s['ochiai_norm']:.3f}) + "
            f"{(1-alpha):.2f}*Evidence({s['evidence_score']:.3f}) (Ochiai raw {s['ochiai']:.3f}; "
            f"failed_implicated={s['failed']}, passed_implicated={s['passed']}, total_failed={s['total_failed']}). "
            f"Signals: stack={s['components_raw']['stack_signal']:.2f}, handler={s['components_raw']['handler_match']:.2f}, "
            f"runtime={s['components_raw']['runtime_exception']:.2f}, network={s['components_raw']['network_api_link']:.2f}, "
            f"console={s['components_raw']['console_link']:.2f}, frequency={s['components_raw']['frequency']:.2f}. "
            f"Why: {reasons}. This is an evidence-based suspect ranking, not proof of root cause."
        )

    def _test_outcomes(self, evidence: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        tests: dict[str, dict[str, Any]] = {}
        for e in evidence:
            tid = e.get("test_id")
            if not tid:
                continue
            rec = tests.setdefault(tid, {"test_id": tid, "status": "unknown", "error_count": 0})
            sev = e.get("severity")
            kind = e.get("kind")
            msg = str(e.get("message") or "").lower()
            is_error = sev in {"ERROR", "CRITICAL"} or kind in {"console_error", "page_error", "error", "stack_trace"}
            # http_exchange 5xx counts as error
            payload = e.get("payload") or {}
            status_code = payload.get("status_code")
            if kind == "http_exchange" and isinstance(status_code, int) and status_code >= 500:
                is_error = True
            if kind == "stderr" and ("error" in msg or "traceback" in msg or "exception" in msg):
                is_error = True
            if is_error:
                rec["error_count"] += 1
                rec["status"] = "failed"
            elif rec["status"] == "unknown":
                rec["status"] = "passed"
        # if no tests but we have global errors, create synthetic test
        if not tests and evidence:
            any_err = any((e.get("severity") in {"ERROR", "CRITICAL"}) for e in evidence)
            tests["__execution__"] = {"test_id": "__execution__", "status": "failed" if any_err else "passed", "error_count": 1 if any_err else 0}
        return tests

    @staticmethod
    def _row_evidence(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        d["frames"] = []  # will be parsed by caller's source mapping from stack_trace via evidence model? keep simple
        # parse frames here to avoid dependency on EvidenceStore method
        from ata.execution.stacktrace import parse_stack_trace
        d["frames"] = parse_stack_trace(d.get("stack_trace")) if d.get("stack_trace") else []
        return d

    @staticmethod
    def _row_corr(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        return d

    @staticmethod
    def _row_suspect(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["score_components"] = json.loads(d.pop("score_components_json") or "{}")
        d["evidence_links"] = json.loads(d.pop("evidence_links_json") or "[]")
        d["baseline_scores"] = json.loads(d.pop("baseline_scores_json") or "{}")
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        return d

    @staticmethod
    def _empty(execution_id: str, alpha: float) -> dict[str, Any]:
        return {"execution_id": execution_id, "run": {"status": "missing", "alpha": alpha, "summary": {}}, "suspects": [], "correlations": []}


def _safe_payload(data: dict[str, Any]) -> dict[str, Any]:
    # redact + keep JSON-safe small fields
    cleaned = redact_event_dict(json.loads(json.dumps(data, default=str)))
    # avoid huge frame payloads
    if isinstance(cleaned.get("frame"), dict):
        cleaned["frame"] = {k: cleaned["frame"].get(k) for k in ("file", "line", "column", "function")}
    return cleaned


def read_source_snippet(root_path: str | Path, rel_path: str, line_start: int | None, line_end: int | None, *, radius: int = SNIPPET_RADIUS) -> dict[str, Any]:
    """Read-only snippet from project root; redacted and bounded."""
    root = Path(root_path).resolve()
    rel = _norm_path(rel_path)
    if not rel or ".." in rel.split("/"):
        return {"error": "unsafe_path"}
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return {"error": "not_found"}
    try:
        raw = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"error": "unreadable"}
    center = line_start or 1
    start = max(1, center - radius)
    end = min(len(raw), (line_end or center) + radius)
    if end - start + 1 > MAX_SNIPPET_LINES:
        end = start + MAX_SNIPPET_LINES - 1
    lines = []
    for i in range(start, end + 1):
        lines.append({"line": i, "text": redact_multiline(raw[i - 1])[:500]})
    return {"file_path": rel, "start_line": start, "end_line": end, "lines": lines}
