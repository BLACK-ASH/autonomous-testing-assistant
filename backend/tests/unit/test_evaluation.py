"""Phase 5 evaluation: fixture integrity, baselines B0-B5, metrics, exports, runner."""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ata.core.config.settings import SAHER_OCCUPIED_PORTS
from ata.evaluation.baselines import ALPHA_DEFAULT, BASELINE_IDS, BASELINES, rank_suspects
from ata.evaluation.fixtures import (
    DEFAULT_GROUND_TRUTH,
    apply_patch,
    fixture_digest,
    load_ground_truth,
    materialize_all,
    materialize_variant,
    verify_variant_clean,
)
from ata.evaluation.metrics import aggregate_runs, score_run
from ata.evaluation.results import write_results
from ata.evaluation.runner import (
    ExperimentRunner,
    _canonical_id,
    _port_seed,
    _safe_port,
    build_tests,
)

NODE_BIN = "/opt/ata/node/bin/node"


def _evidence() -> list[dict[str, Any]]:
    return [
        {
            "id": "e1", "test_id": "t_fail", "source": "project_test", "kind": "stderr",
            "severity": "ERROR", "message": "TypeError: Cannot read properties of undefined (reading 'name')",
            "stack_trace": "TypeError: boom\n    at updateUser (/tmp/ata-workspace/server/routes/users.js:12:20)",
            "frames": [{"file": "server/routes/users.js", "line": 12}],
        },
        {
            "id": "e2", "test_id": "t_fail", "source": "browser", "kind": "page_error",
            "severity": "ERROR", "message": "Uncaught TypeError: Cannot read properties of undefined (reading 'profile')",
            "stack_trace": "TypeError: boom\n    at renderUsers (http://127.0.0.1:19100/client-app.js:4:11)",
            "frames": [{"file": "public/client-app.js", "line": 4}],
        },
        {
            "id": "e3", "test_id": "t_fail", "source": "browser", "kind": "network_request",
            "severity": "INFO", "message": "GET /api/users",
            "payload": {"method": "GET", "path": "/api/users", "status_code": 500},
        },
        {"id": "e4", "test_id": "t_pass", "source": "api", "kind": "http_exchange",
         "severity": "INFO", "message": "GET /api/health -> 200",
         "payload": {"method": "GET", "path": "/api/health", "status_code": 200}},
    ]


def _correlations() -> list[dict[str, Any]]:
    return [
        {"id": "c1", "kind": "stack_frame_to_symbol", "evidence_id": "e1", "symbol_id": "s1",
         "confidence": 0.95, "payload": {"depth": 0, "top_in_project_frame": True}},
        {"id": "c2", "kind": "stack_frame_to_symbol", "evidence_id": "e2", "symbol_id": "s2",
         "confidence": 0.95, "payload": {"depth": 0, "top_in_project_frame": True}},
        {"id": "c3", "kind": "browser_to_api_evidence", "evidence_id": "e3", "symbol_id": "s2",
         "confidence": 0.6, "payload": {}},
    ]


def _localization() -> dict[str, Any]:
    return {
        "run": {"status": "ok"},
        "correlations": _correlations(),
        "suspects": [
            {
                "symbol_id": "s1", "symbol_name": "updateUser",
                "file_path": "server/routes/users.js", "line_start": 10, "line_end": 20,
                "score": 0.9, "evidence_links": ["e1"],
                "score_components": {"ochiai": 0.85, "ochiai_norm": 0.85, "failed_implicated": 1.0, "passed_implicated": 0.0,
                                     "signals": {"stack_signal": 0.95, "runtime_exception": 1.0,
                                                 "console_link": 0.0, "network_api_link": 0.0}},
                "baseline_scores": {"B5_combined": 0.9, "B3_ochiai_only": 0.85},
                "payload": {"correlation_ids": ["c1"]},
            },
            {
                "symbol_id": "s2", "symbol_name": "renderUsers",
                "file_path": "public/client-app.js", "line_start": 1, "line_end": 8,
                "score": 0.8, "evidence_links": ["e2", "e3"],
                "score_components": {"ochiai": 0.2, "ochiai_norm": 0.2, "failed_implicated": 0.2, "passed_implicated": 0.0,
                                     "signals": {"stack_signal": 0.9, "runtime_exception": 0.0,
                                                 "console_link": 1.0, "network_api_link": 0.6}},
                "baseline_scores": {"B5_combined": 0.8, "B3_ochiai_only": 0.2},
                "payload": {"correlation_ids": ["c2", "c3"]},
            },
            {
                "symbol_id": "s3", "symbol_name": "dispatch",
                "file_path": "server/app.js", "line_start": 30, "line_end": 40,
                "score": 0.0, "evidence_links": [],
                "score_components": {"ochiai": 0.0, "ochiai_norm": 0.0, "failed_implicated": 0.0, "passed_implicated": 1.0,
                                     "signals": {}},
                "baseline_scores": {"B5_combined": 0.0, "B3_ochiai_only": 0.0},
                "payload": {"correlation_ids": []},
            },
        ],
    }


def test_ground_truth_manifest_and_fixture_integrity(tmp_path: Path) -> None:
    gt = load_ground_truth()
    assert len(gt["defects"]) >= 10
    assert DEFAULT_GROUND_TRUTH.is_file()
    assert "seed" not in {k.lower() for k in gt}
    base = Path(gt["_base_path"])
    assert (base / "package.json").is_file()
    assert not (base / "ground_truth.json").exists()

    # Every declared patch is unique and produces only the intended diff.
    variants = materialize_all(tmp_path / "variants", ground_truth=gt)
    assert set(variants) == {d["id"] for d in gt["defects"]}
    digests = {did: fixture_digest(p) for did, p in variants.items()}
    assert len(set(digests.values())) == len(digests)
    for defect in gt["defects"]:
        variant = variants[defect["id"]]
        verify_variant_clean(variant, defect, base)
        text = (variant / defect["patch"]["path"]).read_text(encoding="utf-8")
        for label in ("ground_truth", "expected_failing_tests", "plausible_locations", defect["name"]):
            assert label not in text
        assert defect["patch"]["new"] in text
        assert defect["patch"]["old"] not in text
        # Rematerialization is deterministic.
        assert fixture_digest(materialize_variant(defect, tmp_path / "again" / defect["id"], base_path=base)) == digests[defect["id"]]

    clean = subprocess.run([shutil.which("node") or NODE_BIN, "--test", "tests/*.test.js"],
                           cwd=base, capture_output=True, text=True, check=False)
    assert clean.returncode == 0, clean.stdout + clean.stderr


def test_ground_truth_validation_rejects_corruption(tmp_path: Path) -> None:
    gt = json.loads(DEFAULT_GROUND_TRUTH.read_text(encoding="utf-8"))
    good = tmp_path / "gt.json"
    good.write_text(json.dumps(gt), encoding="utf-8")
    assert len(load_ground_truth(good)["defects"]) == 12

    broken = dict(gt, defects=gt["defects"][:2])
    bad = tmp_path / "small.json"
    bad.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(ValueError, match="at least 10"):
        load_ground_truth(bad)

    dup = dict(gt, defects=gt["defects"] + [gt["defects"][0]])
    bad.write_text(json.dumps(dup), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_ground_truth(bad)

    bad_patch = json.loads(json.dumps(gt))
    bad_patch["defects"][0]["patch"]["old"] = "not present in any file"
    bad.write_text(json.dumps(bad_patch), encoding="utf-8")
    with pytest.raises(ValueError, match="patch anchor"):
        load_ground_truth(bad)

    with pytest.raises(ValueError, match="anchor count"):
        apply_patch("a b a", {"old": "a", "new": "c"})


def test_baseline_definitions_match_documentation() -> None:
    assert BASELINE_IDS == ("B0", "B1", "B2", "B3", "B4", "B5")
    assert ALPHA_DEFAULT == 0.5
    assert BASELINES["B0"]["test_suite"] == "existing"
    assert BASELINES["B1"]["evidence_scope"] == "browser_only"
    assert BASELINES["B2"]["evidence_scope"] == "stack_runtime_only"
    assert "Ochiai" in BASELINES["B3"]["name"]
    assert "sqrt(total_failed" in BASELINES["B3"]["scoring"]
    assert BASELINES["B4"]["test_suite"] == "source_informed"
    assert BASELINES["B4"]["evidence_scope"] == "stack_runtime_only"
    assert BASELINES["B5"]["test_suite"] == "full"
    assert BASELINES["B5"]["evidence_scope"] == "correlated_browser_api_backend"
    assert "combined (0.5*Ochiai_norm + 0.5*Evidence)" == BASELINES["B5"]["scoring"]


@pytest.mark.parametrize("baseline,expected_top", [
    ("B0", "updateUser"), ("B1", "renderUsers"), ("B2", "updateUser"),
    ("B3", "updateUser"), ("B4", "updateUser"), ("B5", "updateUser"),
])
def test_baseline_ranking_is_deterministic_and_isolated(baseline: str, expected_top: str) -> None:
    loc = _localization()
    ev = _evidence()
    r1 = rank_suspects(baseline, loc, ev)
    r2 = rank_suspects(baseline, loc, ev)
    assert r1 == r2
    assert r1 and r1[0]["symbol_name"] == expected_top
    assert all(c["rank"] == i for i, c in enumerate(r1, start=1))
    assert all(c["score"] >= 0.15 for c in r1)
    assert all(c["symbol_name"] != "dispatch" for c in r1)
    if baseline == "B1":
        assert all(c["signals"].get("stack_signal") == 0.0 for c in r1)
    if baseline in {"B2", "B4"}:
        assert all(set(c["signals"]) == {"stack_signal", "runtime_exception"} for c in r1)
    if baseline == "B3":
        assert all("ochiai" in c["signals"] for c in r1)


def test_ranking_excludes_unverified_or_unlinked_predictions() -> None:
    loc = _localization()
    ev = _evidence()
    # No evidence at all -> no predictions.
    assert rank_suspects("B5", loc, []) == []
    # Only passing evidence -> no failure-linked predictions.
    passing = [
        {"id": "p1", "test_id": "t_pass", "source": "project_test", "kind": "stdout",
         "severity": "INFO", "message": "all ok"},
        {"id": "p2", "test_id": "t_pass", "source": "browser", "kind": "network_request",
         "severity": "INFO", "message": "GET /api/health -> 200"},
    ]
    assert rank_suspects("B5", loc, passing) == []
    # Browser-only baseline ignores backend stack evidence completely.
    browser_only = [e for e in ev if e["source"] == "browser"]
    ranks = rank_suspects("B1", loc, browser_only)
    assert ranks and all(c["symbol_name"] == "renderUsers" for c in ranks)


def test_metric_edge_cases_and_match_rules() -> None:
    gt = load_ground_truth()
    d04 = next(d for d in gt["defects"] if d["id"] == "D04")
    ev = _evidence()
    tests = {"t_fail": "failed", "t_pass": "passed"}
    loc = _localization()

    # Exact primary match when detection succeeds.
    preds = rank_suspects("B2", loc, ev)
    exact = score_run(defect={**d04, "file": "server/routes/users.js", "symbol": "updateUser",
                              "expected_failing_tests": ["t_fail"]},
                      predictions=preds, executed_tests=tests,
                      expected_failing_tests=["t_fail"], evidence=ev,
                      analysis={"surfaces": [1, 2]}, regression_passed=True)
    assert exact["detected"] and exact["reproduction"]
    assert exact["first_rank_symbol"] == 1 and exact["mrr"] == 1.0
    assert exact["symbol_top1"] and exact["symbol_top3"] and exact["symbol_top5"]
    assert exact["symbol_precision_at_3"] == pytest.approx(1 / 3)
    assert exact["symbol_recall_at_1"] == 1.0
    assert exact["file_top1"] and exact["file_mrr"] == 1.0
    assert exact["regression_verified"]
    assert exact["evidence_checklist"]["clean_base_regression_ok"]

    # Plausible-only location never counts as an exact success.
    plausible = score_run(defect={**d04, "expected_failing_tests": ["t_fail"]},
                          predictions=[{**preds[0], "symbol_name": "dispatch", "file_path": "server/app.js"}],
                          executed_tests=tests, expected_failing_tests=["t_fail"], evidence=ev)
    assert plausible["plausible_top1"] is True
    assert plausible["symbol_top1"] is False and plausible["file_top1"] is False
    assert plausible["mrr"] == 0.0 and plausible["file_mrr"] == 0.0

    # No detection => zero localization credit even with a perfect prediction.
    undetected = score_run(defect={**d04, "expected_failing_tests": ["t_fail"]},
                           predictions=preds, executed_tests={"t_pass": "passed"},
                           expected_failing_tests=["t_fail"], evidence=ev, regression_passed=False)
    assert not undetected["detected"]
    assert undetected["symbol_top1"] is False and undetected["file_top1"] is False
    assert undetected["plausible_top1"] is False
    assert undetected["mrr"] == 0.0 and undetected["prediction_count"] == len(preds)
    assert undetected["regression_verified"] is False

    # Reciprocal rank at rank 3 and empty predictions.
    ranked3 = [
        {**preds[0], "rank": 1, "file_path": "a.js", "symbol_name": "a"},
        {**preds[0], "rank": 2, "file_path": "b.js", "symbol_name": "b"},
        {**preds[0], "rank": 3, "file_path": "server/routes/users.js", "symbol_name": "updateUser"},
    ]
    r3 = score_run(defect={**d04, "expected_failing_tests": ["t_fail"]}, predictions=ranked3,
                   executed_tests=tests, expected_failing_tests=["t_fail"], evidence=ev)
    assert r3["first_rank_symbol"] == 3 and r3["mrr"] == pytest.approx(1 / 3)
    assert r3["symbol_top1"] is False and r3["symbol_top3"] is True
    empty = score_run(defect={**d04, "expected_failing_tests": ["t_fail"]}, predictions=[],
                      executed_tests=tests, expected_failing_tests=["t_fail"], evidence=ev)
    assert empty["mrr"] == 0.0 and empty["prediction_count"] == 0


def test_aggregation_and_results_export(tmp_path: Path) -> None:
    gt = load_ground_truth()
    gt_full = {**gt, "defects": gt["defects"][:2], "baseline_ids": ["B0", "B5"],
               "baseline_definitions": {k: v for k, v in BASELINES.items()}}
    runs = []
    for bid in ("B0", "B5"):
        for did in ("D01", "D04"):
            for repeat in (1, 2):
                runs.append({
                    "experiment_id": "exp_test", "repeat": repeat, "defect_id": did,
                    "defect_name": did, "defect_category": "test",
                    "ground_truth_file": "server/routes/users.js", "ground_truth_symbol": "updateUser",
                    "baseline_id": bid, "baseline_name": BASELINES[bid]["name"],
                    "test_suite": BASELINES[bid]["test_suite"], "evidence_scope": BASELINES[bid]["evidence_scope"],
                    "status": "ok", "execution_id": f"e-{bid}-{did}-{repeat}", "variant_digest": "abc",
                    "metrics": {
                        "detected": 1.0, "reproduction": 1.0, "symbol_top1": 1.0 if did == "D04" else 0.0,
                        "symbol_top3": 0.0, "symbol_top5": 0.0, "file_top1": 1.0 if did == "D04" else 0.0,
                        "file_top3": 0.0, "file_top5": 0.0, "mrr": 1.0 if did == "D04" else 0.0,
                        "file_mrr": 1.0 if did == "D04" else 0.0, "evidence_completeness_pct": 88.0,
                        "regression_verified": 1.0, "wall_time_s": 2.0 + repeat,
                        "prediction_count": 1, "first_rank_symbol": 1 if did == "D04" else None,
                        "expected_failures_observed": ["t_fail"],
                        "coverage": {"tests_executed": 16, "tests_total_canonical": 16},
                    },
                    "predictions": [{"file_path": "server/routes/users.js", "symbol_name": "updateUser", "rank": 1}],
                })
    agg = aggregate_runs(runs, ground_truth=gt_full)
    assert agg["overall"]["total_runs"] == 8 and agg["overall"]["detection_rate"] == 1.0
    assert agg["per_baseline"]["B5"]["metrics"]["wall_time_s"]["mean"] == 3.5
    assert agg["per_baseline"]["B5"]["metrics"]["wall_time_s"]["variance"] == 0.25
    assert agg["per_baseline"]["B5"]["repeats"] == 2
    assert agg["per_baseline"]["B5"]["incomplete_runs"] == 0

    manifest = {"experiment_id": "exp_test", "fixture_id": gt["fixture_id"],
                "repeats": 2, "ground_truth": {k: v for k, v in gt_full.items() if not k.startswith("_")}}
    out = tmp_path / "exp_test"
    paths = write_results(out, runs, agg, manifest)
    assert len(paths) == 9 and all(Path(p).is_file() and Path(p).stat().st_size > 0 for p in paths.values())
    with (out / "results.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 8
    assert {"baseline_id", "defect_id", "mrr", "symbol_top1", "wall_time_s", "variant_digest"} <= set(rows[0])
    with (out / "baseline_summary.csv").open(encoding="utf-8", newline="") as fh:
        summary = list(csv.DictReader(fh))
    assert len(summary) == 2
    assert all(float(row["reproduction_rate"]) == agg["per_baseline"][row["baseline_id"]]["reproduction_rate"]
               for row in summary)
    with (out / "defect_breakdown.csv").open(encoding="utf-8", newline="") as fh:
        assert len(list(csv.DictReader(fh))) == 4
    assert [json.loads(line) for line in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()] == runs
    assert "B0" in (out / "tables.md").read_text(encoding="utf-8")
    graphs = json.loads((out / "research_graphs.json").read_text(encoding="utf-8"))
    assert set(graphs["per_baseline"]) == {"B0", "B5"}
    assert len(graphs["runs"]) == 8


def test_reproduction_rate_and_incomplete_runs_are_excluded_from_means() -> None:
    gt = load_ground_truth()
    gt_sub = {**gt, "defects": gt["defects"][:1], "baseline_ids": ["B5"],
              "baseline_definitions": {"B5": BASELINES["B5"]}}

    def make_run(repeat: int, detected: bool, status: str = "ok") -> dict[str, Any]:
        return {
            "status": status, "baseline_id": "B5", "defect_id": "D01", "repeat": repeat,
            "metrics": {
                "detected": float(detected), "reproduction": float(detected),
                "symbol_top1": float(detected), "symbol_top3": float(detected), "mrr": float(detected),
                "wall_time_s": 10.0, "peak_rss_kb": 1000.0, "artifact_size_bytes": 100.0,
                "evidence_completeness_pct": 50.0, "regression_verified": 1.0,
            },
        }

    complete = [make_run(1, True), make_run(2, True), make_run(3, True)]
    agg = aggregate_runs(complete, ground_truth=gt_sub)
    # D01 failed in all 3 repeats -> reproducible; detection rate 1.0.
    assert agg["per_baseline"]["B5"]["reproduction_rate"] == 1.0
    assert agg["overall"]["reproduction_rate"] == 1.0
    assert agg["per_baseline"]["B5"]["metrics"]["symbol_top1"]["mean"] == 1.0

    flaky = [make_run(1, True), make_run(2, False), make_run(3, False)]
    flaky_agg = aggregate_runs(flaky, ground_truth=gt_sub)
    assert flaky_agg["per_baseline"]["B5"]["reproduction_rate"] == 0.0
    assert flaky_agg["per_baseline"]["B5"]["detection_rate"] == 0.3333
    assert flaky_agg["per_baseline"]["B5"]["metrics"]["symbol_top1"]["mean"] == pytest.approx(1 / 3)

    with_incomplete = [make_run(1, True), make_run(2, True, status="incomplete"), make_run(3, True)]
    inc_agg = aggregate_runs(with_incomplete, ground_truth=gt_sub)
    assert inc_agg["per_baseline"]["B5"]["runs"] == 3
    assert inc_agg["per_baseline"]["B5"]["complete_runs"] == 2
    assert inc_agg["per_baseline"]["B5"]["incomplete_runs"] == 1
    assert inc_agg["per_baseline"]["B5"]["metrics"]["wall_time_s"]["mean"] == 10.0
    assert inc_agg["per_baseline"]["B5"]["metrics"]["mrr"]["mean"] == 1.0
    assert inc_agg["per_baseline"]["B5"]["repeats"] == 3
    assert inc_agg["overall"]["incomplete_runs"] == 1


def test_coverage_derived_from_analysis() -> None:
    gt = load_ground_truth()
    d04 = next(d for d in gt["defects"] if d["id"] == "D04")
    analysis = {"test_cases": [{"rel_path": "tests/a.test.js"}, {"rel_path": "tests/b.test.js"}],
                "surfaces": [1, 2, 3, 4]}
    m = score_run(defect=d04, predictions=[], executed_tests={"proj_a": "passed", "api_x": "passed", "browser_y": "passed"},
                  expected_failing_tests=d04["expected_failing_tests"], evidence=_evidence(), analysis=analysis)
    assert m["coverage"]["tests_total_canonical"] == 6
    assert m["coverage"]["surfaces_discovered"] == 4
    assert m["coverage"]["workflow_surface_coverage"] == 0.5


def test_runner_helpers_never_touch_saher_ports() -> None:
    assert _canonical_id("api_", "GET /api/users/:id") == "api_get_api_users_id"
    assert _port_seed("a:b") == _port_seed("a:b")
    assert _port_seed("a:b") != _port_seed("a:c")
    port = _safe_port(7)
    assert 19100 <= port < 19500
    assert port not in SAHER_OCCUPIED_PORTS
    analysis = {
        "test_cases": [{"rel_path": "tests/users.test.js"}, {"rel_path": "README.md"}],
        "surfaces": [
            {"kind": "api_endpoint", "method": "GET", "path": "/api/users"},
            {"kind": "api_endpoint", "method": "USE", "path": "/api/middleware"},
            {"kind": "route", "path": "/users"},
        ],
    }
    existing = build_tests(analysis, "existing", port=port)
    informed = build_tests(analysis, "source_informed", port=port)
    full = build_tests(analysis, "full", port=port)
    assert [t["id"] for t in existing] == ["proj_tests_users_test_js"]
    assert len(informed) == 2
    assert len(full) == 3
    assert all(t["id"] for t in full)
    assert informed[0]["server"]["command"] == [NODE_BIN, "server/app.js"]
    assert informed[0]["server"]["port"] == port


def test_runner_rejects_unsafe_experiment_ids_and_existing_bundles(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="experiment_id"):
        ExperimentRunner(output_dir=tmp_path, experiment_id="../escape")
    with pytest.raises(ValueError, match="experiment_id"):
        ExperimentRunner(output_dir=tmp_path, experiment_id="a/b")

    runner = ExperimentRunner(output_dir=tmp_path, repeats=1, defect_ids=["D04"],
                              baseline_ids=["B0"], experiment_id="fixed_exp")
    runner.bundle_dir.mkdir(parents=True, exist_ok=True)
    (runner.bundle_dir / "runs.jsonl").write_text("prior result\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="already exists"):
        runner.run()
    assert (runner.bundle_dir / "runs.jsonl").read_text(encoding="utf-8") == "prior result\n"


def test_full_b0_b5_single_defect_and_repeat_reproducibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "out" / "_state" / "exp_repro_test"))
    runner = ExperimentRunner(
        output_dir=tmp_path / "out", repeats=2, defect_ids=["D04"],
        experiment_id="exp_repro_test",
    )
    result = runner.run()
    runs = [json.loads(line) for line in (Path(result["bundle_dir"]) / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(runs) == 12
    assert all(r["status"] == "ok" for r in runs)
    assert all(r["metrics"]["regression_verified"] for r in runs)
    assert all(r["metrics"]["analysis_time_s"] > 0 for r in runs)
    assert len({r["variant_digest"] for r in runs}) == 1
    assert result["aggregated"]["per_baseline"]["B5"]["repeats"] == 2
    # B4 runs only source-informed tests, which do not exercise D04's PUT handler.
    assert all(r["metrics"]["detected"] for r in runs if r["baseline_id"] != "B4")
    assert all(not r["metrics"]["detected"] for r in runs if r["baseline_id"] == "B4")
    for repeat in (1, 2):
        subset = [r for r in runs if r["repeat"] == repeat]
        assert {r["baseline_id"] for r in subset} == set(BASELINE_IDS)
        by_baseline = {r["baseline_id"]: (r["metrics"]["symbol_top1"], r["metrics"]["mrr"]) for r in subset}
        assert by_baseline["B5"] == (1, 1.0)
        assert by_baseline["B2"] == (1, 1.0)
        assert by_baseline["B0"] == (1, 1.0)
    # Repeats use isolated materialized variants and deterministic scoring.
    for bid in BASELINE_IDS:
        r1 = next(r for r in runs if r["baseline_id"] == bid and r["repeat"] == 1)
        r2 = next(r for r in runs if r["baseline_id"] == bid and r["repeat"] == 2)
        assert r1["metrics"]["mrr"] == r2["metrics"]["mrr"]
        assert r1["metrics"]["detected"] == r2["metrics"]["detected"]
        # Symbol IDs are per-analysis UUIDs; rank/score/location verdicts must match.
        strip_id = lambda preds: [{k: v for k, v in p.items() if k != "symbol_id"} for p in preds]
        assert strip_id(r1["predictions"]) == strip_id(r2["predictions"])
