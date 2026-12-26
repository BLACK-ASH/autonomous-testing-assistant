"""Exact baseline definitions (B0-B5) and deterministic per-baseline suspect ranking.

Definitions follow docs/research-evaluation.md and docs/analysis-and-inference.md.
Baseline scores are derived only from the evidence/correlations allowed for that
baseline; static route context alone never constitutes a prediction.
"""

from __future__ import annotations

from typing import Any

from ata.core.logging.redaction import redact_multiline
from ata.localization.service import WEIGHTS

ALPHA_DEFAULT = 0.5
MIN_PREDICTION_SCORE = 0.15

BASELINES: dict[str, dict[str, Any]] = {
    "B0": {
        "name": "Existing project tests only",
        "test_suite": "existing",
        "evidence_scope": "correlated_browser_api_backend",
        "scoring": "combined (0.5*Ochiai_norm + 0.5*Evidence)",
        "isolates": "test-generation contribution (no source-informed probes)",
    },
    "B1": {
        "name": "Browser-only evidence",
        "test_suite": "full",
        "evidence_scope": "browser_only",
        "scoring": "0.7*console_link + 0.3*network_api_link (browser-derived)",
        "isolates": "browser console/page/network signals",
    },
    "B2": {
        "name": "Stack trace / runtime only",
        "test_suite": "full",
        "evidence_scope": "stack_runtime_only",
        "scoring": "0.75*stack_signal + 0.25*runtime_exception",
        "isolates": "stack frames and runtime errors",
    },
    "B3": {
        "name": "SBFL Ochiai only",
        "test_suite": "full",
        "evidence_scope": "test_implication_only",
        "scoring": "failed(s)/sqrt(total_failed*(failed(s)+passed(s)))",
        "isolates": "evidence-based test-to-symbol implication (no coverage instrumentation)",
    },
    "B4": {
        "name": "Source-informed tests only + single evidence source (B2)",
        "test_suite": "source_informed",
        "evidence_scope": "stack_runtime_only",
        "scoring": "0.75*stack_signal + 0.25*runtime_exception",
        "isolates": "source-informed test generation with stack/runtime evidence",
    },
    "B5": {
        "name": "Combined full approach",
        "test_suite": "full",
        "evidence_scope": "correlated_browser_api_backend",
        "scoring": "combined (0.5*Ochiai_norm + 0.5*Evidence)",
        "isolates": "full combined approach",
    },
}

BASELINE_IDS = tuple(BASELINES)


def _test_outcomes(evidence: list[dict[str, Any]]) -> dict[str, str]:
    """Mirror LocalizationService._test_outcomes for failure-linked evidence checks."""
    tests: dict[str, str] = {}
    for e in evidence:
        tid = e.get("test_id")
        if not tid:
            continue
        sev = e.get("severity")
        kind = e.get("kind")
        msg = redact_multiline(str(e.get("message") or "")).lower()
        is_error = sev in {"ERROR", "CRITICAL"} or kind in {"console_error", "page_error", "error", "stack_trace"}
        status_code = (e.get("payload") or {}).get("status_code")
        if kind == "http_exchange" and isinstance(status_code, int) and status_code >= 500:
            is_error = True
        if kind == "stderr" and ("error" in msg or "traceback" in msg or "exception" in msg):
            is_error = True
        if is_error or tests.get(tid) != "failed":
            tests[tid] = "failed" if is_error else "passed"
    return tests


def _safe(v: Any) -> float:
    try:
        return float(max(0.0, min(1.0, float(v))))
    except (TypeError, ValueError):
        return 0.0


def _allowed_evidence(baseline_id: str, evidence: list[dict[str, Any]]) -> set[str]:
    scope = BASELINES[baseline_id]["evidence_scope"]
    if scope == "browser_only":
        return {e["id"] for e in evidence if e.get("source") == "browser"}
    if scope in {"stack_runtime_only", "test_implication_only", "correlated_browser_api_backend"}:
        return {e["id"] for e in evidence}
    raise ValueError(f"unsupported evidence scope: {scope}")


def _signals(
    baseline_id: str,
    corrs: list[dict[str, Any]],
    ev_by_id: dict[str, dict[str, Any]],
    allowed_eids: set[str],
    suspect: dict[str, Any],
) -> tuple[float, dict[str, float], bool]:
    """Return (score, signals, has_evidence) for one suspect under a baseline.

    Uses the suspect's own correlation/evidence links so ablations match the
    shared LocalizationService aggregation exactly.
    """
    scope = BASELINES[baseline_id]["evidence_scope"]
    comps = suspect.get("score_components") or {}
    raw = comps.get("signals") or {}
    if scope == "correlated_browser_api_backend":
        score = _safe(suspect.get("baseline_scores", {}).get("B5_combined", suspect.get("score")))
        return score, {k: _safe(raw.get(k)) for k in WEIGHTS}, bool(corrs)
    if scope == "test_implication_only":
        score = _safe(comps.get("ochiai"))
        return score, {
            "ochiai": score,
            "failed_implicated": _safe(comps.get("failed_implicated")),
            "passed_implicated": _safe(comps.get("passed_implicated")),
        }, bool(corrs)

    relevant = [c for c in corrs if c.get("evidence_id") in allowed_eids]
    if scope == "browser_only":
        relevant = [c for c in relevant if c.get("kind") in {"stack_frame_to_symbol", "browser_to_api_evidence"}]
    elif scope == "stack_runtime_only":
        relevant = [c for c in relevant if c.get("kind") == "stack_frame_to_symbol"]
    else:
        raise ValueError(f"unsupported evidence scope: {scope}")

    stacked = 0.0
    api_link = 0.0
    for c in relevant:
        payload = c.get("payload") or {}
        conf = _safe(c.get("confidence_score") if c.get("confidence_score") is not None else c.get("confidence"))
        if c.get("kind") == "stack_frame_to_symbol":
            depth = int(payload.get("depth") or 0)
            sig = max(0.0, 1.0 - (depth * 0.12)) * conf
            if payload.get("top_in_project_frame"):
                sig = max(sig, 0.95 * conf)
            stacked = max(stacked, _safe(sig))
        elif c.get("kind") == "browser_to_api_evidence":
            api_link = max(api_link, conf)

    linked = [ev_by_id[c["evidence_id"]] for c in relevant if c["evidence_id"] in ev_by_id]
    console = 1.0 if any(e.get("source") == "browser" and e.get("kind") in {"console_error", "page_error"} for e in linked) else 0.0
    runtime = 1.0 if any(e.get("source") in {"backend", "project_test"} and e.get("severity") in {"ERROR", "CRITICAL"} for e in linked) else 0.0

    if scope == "browser_only":
        return _safe(0.7 * console + 0.3 * api_link), {
            "console_link": console, "network_api_link": api_link, "stack_signal": 0.0
        }, bool(linked)
    if scope == "stack_runtime_only":
        return _safe(0.75 * stacked + 0.25 * runtime), {
            "stack_signal": stacked, "runtime_exception": runtime
        }, bool(linked)
    raise ValueError(f"unsupported evidence scope: {scope}")


def rank_suspects(
    baseline_id: str,
    localization: dict[str, Any],
    evidence: list[dict[str, Any]],
    *,
    min_score: float = MIN_PREDICTION_SCORE,
) -> list[dict[str, Any]]:
    """Deterministic ranking; zero-score / static-only candidates are excluded.

    A prediction requires score >= min_score AND failure-linked evidence
    (never count an unverified localization as a successful prediction).
    """
    if baseline_id not in BASELINES:
        raise ValueError(f"unknown baseline: {baseline_id}")
    ev_by_id = {e["id"]: e for e in evidence if e.get("id")}
    allowed_eids = _allowed_evidence(baseline_id, evidence)
    outcomes = _test_outcomes(evidence)
    failing_tests = {tid for tid, status in outcomes.items() if status == "failed"}
    corrs = localization.get("correlations") or []

    corrs_by_id = {c["id"]: c for c in corrs if c.get("id")}

    candidates: list[dict[str, Any]] = []
    for suspect in localization.get("suspects") or []:
        sid = suspect.get("symbol_id")
        corr_ids = (suspect.get("payload") or {}).get("correlation_ids") or []
        suspect_corrs = [corrs_by_id[cid] for cid in corr_ids if cid in corrs_by_id]
        score, signals, has_linked = _signals(baseline_id, suspect_corrs, ev_by_id, allowed_eids, suspect)
        if score <= 0.0 or score < min_score or not has_linked:
            continue
        evidence_ids = list(suspect.get("evidence_links") or [])
        evidence_ids.extend(c.get("evidence_id") for c in suspect_corrs if c.get("evidence_id"))
        failure_linked = any(
            eid in ev_by_id and eid in allowed_eids
            and (
                ev_by_id[eid].get("severity") in {"ERROR", "CRITICAL"}
                or ev_by_id[eid].get("test_id") in failing_tests
            )
            for eid in evidence_ids
        )
        if not failure_linked:
            continue
        candidates.append({
            "baseline": baseline_id,
            "score": round(score, 6),
            "signals": {k: round(v, 6) for k, v in signals.items()},
            "file_path": suspect.get("file_path"),
            "symbol_id": sid,
            "symbol_name": suspect.get("symbol_name"),
            "line_start": suspect.get("line_start"),
            "line_end": suspect.get("line_end"),
        })

    candidates.sort(key=lambda c: (
        -c["score"],
        -c["signals"].get("stack_signal", 0.0),
        -c["signals"].get("failed_implicated", 0.0),
        -(1.0 if c["symbol_id"] else 0.0),
        c["file_path"] or "",
        c["line_start"] or 10**9,
        c["symbol_name"] or "",
        c["symbol_id"] or "",
    ))
    for rank, c in enumerate(candidates, start=1):
        c["rank"] = rank
    return candidates
