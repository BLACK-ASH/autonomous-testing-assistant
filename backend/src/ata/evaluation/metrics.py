"""Documented evaluation metrics (docs/research-evaluation.md) with strict match rules.

Unverified localizations never count as successful predictions: a positive match
requires verified detection and a failure-linked ranked prediction.
"""

from __future__ import annotations

import math
from typing import Any


def _mean_std(values: list[float]) -> dict[str, float]:
    if not values:
        return {"mean": 0.0, "variance": 0.0, "std": 0.0}
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    return {"mean": round(mean, 6), "variance": round(variance, 6), "std": round(math.sqrt(variance), 6)}


def score_run(
    *,
    defect: dict[str, Any],
    predictions: list[dict[str, Any]],
    executed_tests: dict[str, str],
    expected_failing_tests: list[str],
    evidence: list[dict[str, Any]],
    analysis: dict[str, Any] | None = None,
    regression_passed: bool = True,
    localization_status: str = "ok",
) -> dict[str, Any]:
    """Compute per-run metrics for one (defect, baseline, repeat) evaluation."""
    expected = set(expected_failing_tests)
    observed_failures = {tid for tid, status in executed_tests.items() if status == "failed"}
    expected_failures_observed = sorted(expected & observed_failures)
    detected = bool(expected_failures_observed)
    reproduction = detected
    primary_file = defect["file"]
    primary_symbol = defect["symbol"]

    ranked = [p for p in predictions if p.get("rank", 0) > 0]
    def hits(k: int, *, symbol: bool = True, plausible: bool = False) -> list[dict[str, Any]]:
        if not detected:
            return []
        locs = defect["plausible_locations"] if plausible else [{"file": primary_file, "symbol": primary_symbol}]
        targets = {(loc["file"], loc.get("symbol")) for loc in locs}
        out = []
        for p in ranked[:k]:
            key = (p.get("file_path"), p.get("symbol_name") if symbol else None)
            if symbol:
                if key in targets:
                    out.append(p)
            elif p.get("file_path") in {loc["file"] for loc in locs}:
                out.append(p)
        return out

    first_rank: int | None = None
    first_file_rank: int | None = None
    if detected:
        for p in ranked:
            if first_rank is None and p.get("file_path") == primary_file and p.get("symbol_name") == primary_symbol:
                first_rank = int(p["rank"])
            if first_file_rank is None and p.get("file_path") == primary_file:
                first_file_rank = int(p["rank"])
    mrr = (1.0 / first_rank) if first_rank else 0.0
    file_mrr = (1.0 / first_file_rank) if first_file_rank else 0.0

    precision_recall: dict[str, Any] = {}
    for k in (1, 3, 5):
        sym_hit = bool(hits(k))
        file_hit = bool(hits(k, symbol=False))
        plausible_hit = bool(hits(k, plausible=True))
        precision_recall[f"symbol_top{k}"] = sym_hit
        precision_recall[f"symbol_precision_at_{k}"] = (1.0 / k) if sym_hit else 0.0
        precision_recall[f"symbol_recall_at_{k}"] = 1.0 if sym_hit else 0.0
        precision_recall[f"file_top{k}"] = file_hit
        precision_recall[f"file_precision_at_{k}"] = (1.0 / k) if file_hit else 0.0
        precision_recall[f"file_recall_at_{k}"] = 1.0 if file_hit else 0.0
        precision_recall[f"plausible_top{k}"] = plausible_hit

    sources = {e.get("source") for e in evidence}
    kinds = {e.get("kind") for e in evidence}
    checklist = {
        "project_test_stdout": "project_test" in sources and "stdout" in kinds,
        "project_test_stderr_or_failure": "project_test" in sources and "stderr" in kinds,
        "browser_evidence": "browser" in sources,
        "api_http_exchange": "http_exchange" in kinds,
        "backend_runtime_event": "backend" in sources,
        "stack_trace_frames": any(e.get("frames") for e in evidence),
        "test_results_recorded": bool(executed_tests),
        "localization_status_ok": localization_status == "ok",
        "clean_base_regression_ok": bool(regression_passed),
    }
    evidence_completeness = round(100.0 * sum(checklist.values()) / len(checklist), 2)

    analysis = analysis or {}
    surfaces = analysis.get("surfaces") or []
    canonical_total = len(analysis.get("test_cases") or []) + len(surfaces) if analysis else 16
    canonical_total = canonical_total or 16
    exercised_surfaces = sum(1 for tid in executed_tests if tid.startswith(("api_", "browser_")))
    surface_coverage = min(1.0, exercised_surfaces / len(surfaces)) if surfaces else (len(executed_tests) / canonical_total)
    coverage = {
        "tests_executed": len(executed_tests),
        "tests_total_canonical": canonical_total,
        "test_coverage": round(len(executed_tests) / canonical_total, 4),
        "surfaces_discovered": len(surfaces),
        "workflow_surface_coverage": round(surface_coverage, 4),
    }

    return {
        "detected": detected,
        "reproduction": reproduction,
        "expected_failure_observed": detected,
        "expected_failures_observed": expected_failures_observed,
        "first_rank_symbol": first_rank,
        "first_rank_file": first_file_rank,
        "mrr": round(mrr, 6),
        "file_mrr": round(file_mrr, 6),
        "prediction_count": len(ranked),
        **precision_recall,
        "evidence_completeness_pct": evidence_completeness,
        "evidence_checklist": checklist,
        "coverage": coverage,
        "regression_verified": bool(regression_passed),
    }


def aggregate_runs(runs: list[dict[str, Any]], *, ground_truth: dict[str, Any]) -> dict[str, Any]:
    """Aggregate individual runs by baseline (mean +/- variance across repeats)."""
    ids = [d["id"] for d in ground_truth["defects"]]
    baseline_ids = list(ground_truth.get("baseline_ids") or [])
    metrics = [
        "detected", "reproduction", "symbol_top1", "symbol_top3", "symbol_top5",
        "symbol_precision_at_1", "symbol_precision_at_3", "symbol_precision_at_5",
        "symbol_recall_at_1", "symbol_recall_at_3", "symbol_recall_at_5",
        "file_top1", "file_top3", "file_top5", "file_precision_at_3", "file_recall_at_3",
        "plausible_top1", "plausible_top3", "mrr", "file_mrr",
        "evidence_completeness_pct", "regression_verified",
        "wall_time_s", "analysis_time_s", "execution_time_s", "localization_time_s",
        "peak_rss_kb", "artifact_size_bytes",
    ]
    complete = [r for r in runs if r.get("status") == "ok"]

    def reproduction_rate(subset: list[dict[str, Any]], expected_repeats: int) -> float:
        """Defects reproducibly failing across all repeats / detected defects."""
        detected_defects: list[str] = []
        reproduced = 0
        for did in ids:
            dsubset = [r for r in subset if r.get("defect_id") == did]
            if not dsubset:
                continue
            if any(r["metrics"]["detected"] for r in dsubset):
                detected_defects.append(did)
                if len(dsubset) >= expected_repeats and all(r["metrics"]["detected"] for r in dsubset):
                    reproduced += 1
        return round(reproduced / len(detected_defects), 4) if detected_defects else 0.0

    per_baseline: dict[str, dict[str, Any]] = {}
    for bid in baseline_ids:
        subset = [r for r in runs if r.get("baseline_id") == bid]
        done = [r for r in subset if r.get("status") == "ok"]
        repeats = max((int(r.get("repeat") or 0) for r in subset), default=0) or (len(subset) // len(ids) if ids else 0)
        repeated: dict[str, dict[str, Any]] = {}
        for m in metrics:
            vals = [float(r["metrics"].get(m, 0) or 0) for r in done]
            repeated[m] = _mean_std(vals)
        per_defect: dict[str, dict[str, Any]] = {}
        for did in ids:
            dsubset = [r for r in done if r.get("defect_id") == did]
            ddone = [r for r in subset if r.get("defect_id") == did]
            per_defect[did] = {
                "runs": len(ddone),
                "detection_rate": round(sum(1 for r in dsubset if r["metrics"]["detected"]) / len(dsubset), 4) if dsubset else 0.0,
                "symbol_top1_rate": round(sum(1 for r in dsubset if r["metrics"]["symbol_top1"]) / len(dsubset), 4) if dsubset else 0.0,
                "symbol_top3_rate": round(sum(1 for r in dsubset if r["metrics"]["symbol_top3"]) / len(dsubset), 4) if dsubset else 0.0,
                "mrr": round(sum(r["metrics"]["mrr"] for r in dsubset) / len(dsubset), 4) if dsubset else 0.0,
                "mean_wall_time_s": round(sum(r["metrics"]["wall_time_s"] for r in dsubset) / len(dsubset), 3) if dsubset else 0.0,
                "incomplete_runs": sum(1 for r in ddone if r.get("status") != "ok"),
            }
        detection_rate = round(sum(1 for r in done if r["metrics"]["detected"]) / len(done), 4) if done else 0.0
        per_baseline[bid] = {
            "baseline": dict(ground_truth["baseline_definitions"][bid]),
            "runs": len(subset),
            "complete_runs": len(done),
            "defects": len(ids),
            "repeats": repeats,
            "detection_rate": detection_rate,
            "reproduction_rate": reproduction_rate(done, repeats),
            "incomplete_runs": len(subset) - len(done),
            "metrics": repeated,
            "per_defect": per_defect,
        }
    return {
        "defect_count": len(ids),
        "baseline_ids": baseline_ids,
        "per_baseline": per_baseline,
        "overall": {
            "total_runs": len(runs),
            "complete_runs": len(complete),
            "incomplete_runs": len(runs) - len(complete),
            "detection_rate": round(sum(1 for r in complete if r["metrics"]["detected"]) / len(complete), 4) if complete else 0.0,
            "reproduction_rate": round(
                sum(data["reproduction_rate"] for data in per_baseline.values()) / len(per_baseline), 4
            ) if per_baseline else 0.0,
            "symbol_top1_accuracy": round(sum(1 for r in complete if r["metrics"]["symbol_top1"]) / len(complete), 4) if complete else 0.0,
            "symbol_top3_accuracy": round(sum(1 for r in complete if r["metrics"]["symbol_top3"]) / len(complete), 4) if complete else 0.0,
            "mrr": round(sum(r["metrics"]["mrr"] for r in complete) / len(complete), 4) if complete else 0.0,
            "regression_verification_success_rate": round(sum(1 for r in complete if r["metrics"]["regression_verified"]) / len(complete), 4) if complete else 0.0,
        },
    }
