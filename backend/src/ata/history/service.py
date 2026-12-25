"""Phase 4: persistent execution history + deterministic regression comparison."""

from __future__ import annotations

import json
import re
import sqlite3
from itertools import pairwise
from typing import Any

from ata.core.db.connection import connect
from ata.core.logging.redaction import redact_event_dict

MAX_LIMIT = 200
MAX_WINDOW = 20
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?$")
_PASS = "passed"
_FAIL_STATUSES = {"failed", "error", "timeout", "blocked"}

DEFINITIONS = {
    "new_fail": "baseline passed (or had no failure) and target failed",
    "fixed": "baseline failed and target passed",
    "persistent": "baseline failed and target failed without >1 status flip",
    "flaky_candidate": "more than 1 pass/fail status flip across the comparison window",
    "incomplete_evidence": "missing or non-terminal test outcome in baseline or target; never classified as a regression",
}


class HistoryError(ValueError):
    """Invalid history query or missing execution."""


def normalize_outcome(status: Any) -> str | None:
    """Map a stored test status to pass/fail; unknown or non-terminal -> None."""
    s = str(status or "").lower()
    if s == _PASS:
        return "pass"
    if s in _FAIL_STATUSES:
        return "fail"
    return None


def _json_loads(raw: Any, fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw else fallback
    except (TypeError, ValueError):
        return fallback


def _test_key(result: dict[str, Any]) -> str:
    tid = str(result.get("test_id") or result.get("id") or "").strip()
    if tid:
        return tid
    return f"{result.get('kind', 'unknown')}:{result.get('name', 'unknown')}"


def _outcomes(row: sqlite3.Row) -> dict[str, str]:
    summary = _json_loads(row["summary_json"], {})
    results = summary.get("results") if isinstance(summary, dict) else None
    if not isinstance(results, list):
        return {}
    out: dict[str, str] = {}
    for r in results:
        if isinstance(r, dict):
            norm = normalize_outcome(r.get("status"))
            if norm is not None:
                out[_test_key(r)] = norm
    return out


def _row_brief(row: sqlite3.Row, *, include_summary: bool = False) -> dict[str, Any]:
    summary = _json_loads(row["summary_json"], {})
    item = {
        "id": row["id"],
        "project_id": row["project_id"],
        "status": row["status"],
        "trigger": row["trigger"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "tests_total": summary.get("tests_total") if isinstance(summary, dict) else None,
        "tests_passed": summary.get("tests_passed") if isinstance(summary, dict) else None,
        "tests_failed": summary.get("tests_failed") if isinstance(summary, dict) else None,
        "source_hash": summary.get("source_index_hash") or summary.get("workspace_source_hash_before") if isinstance(summary, dict) else None,
    }
    if include_summary and isinstance(summary, dict):
        item["results"] = summary.get("results", [])
        item["summary"] = summary
    return item


def _check_ts(value: str | None, label: str) -> None:
    if value is not None and not _TS_RE.fullmatch(str(value)):
        raise HistoryError(f"{label} must be an ISO-8601 timestamp")


class HistoryService:
    """Read-only history and regression queries over the local SQLite database."""

    def __init__(self, db_path: Any):
        self.db_path = db_path

    def list_executions(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        trigger: str | None = None,
        since: str | None = None,
        until: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        if not (1 <= int(limit) <= MAX_LIMIT):
            raise HistoryError(f"limit must be between 1 and {MAX_LIMIT}")
        if int(offset) < 0:
            raise HistoryError("offset must be >= 0")
        _check_ts(since, "since")
        _check_ts(until, "until")
        where: list[str] = []
        args: list[Any] = []
        for col, val in (("project_id", project_id), ("status", status), ("trigger", trigger)):
            if val:
                where.append(f"{col} = ?")
                args.append(str(val))
        if since:
            where.append("started_at >= ?")
            args.append(since)
        if until:
            where.append("started_at <= ?")
            args.append(until)
        if q:
            where.append("(id LIKE ? ESCAPE '\\' OR project_id LIKE ? ESCAPE '\\' OR summary_json LIKE ? ESCAPE '\\')")
            like = "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args.extend([like, like, like])
        clause = " WHERE " + " AND ".join(where) if where else ""
        conn = connect(self.db_path)
        try:
            total = conn.execute(f"SELECT COUNT(*) AS n FROM executions{clause}", args).fetchone()["n"]
            rows = conn.execute(
                f"SELECT * FROM executions{clause} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
                [*args, int(limit), int(offset)],
            ).fetchall()
        finally:
            conn.close()
        return {"items": [_row_brief(r) for r in rows], "total": int(total), "limit": int(limit), "offset": int(offset)}

    def get_execution(self, execution_id: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,)).fetchone()
            if row is None:
                raise HistoryError("execution not found")
            item = _row_brief(row, include_summary=True)
            item["config_snapshot"] = redact_event_dict(_json_loads(row["config_snapshot_json"], {}))
            item["evidence_count"] = conn.execute("SELECT COUNT(*) AS n FROM evidence WHERE execution_id = ?", (execution_id,)).fetchone()["n"]
            item["correlations_count"] = conn.execute("SELECT COUNT(*) AS n FROM correlations WHERE execution_id = ?", (execution_id,)).fetchone()["n"]
            loc_row = conn.execute("SELECT summary_json FROM localization_runs WHERE execution_id = ?", (execution_id,)).fetchone()
            item["localization"] = _json_loads(loc_row["summary_json"], {}) if loc_row else {}
            item["reports"] = [
                {k: r[k] for k in ("id", "format", "kind", "size_bytes", "created_at")}
                for r in conn.execute("SELECT id, format, kind, size_bytes, created_at FROM reports WHERE execution_id = ? ORDER BY created_at DESC, id DESC", (execution_id,))
            ]
        finally:
            conn.close()
        return item

    def compare(self, target_id: str, *, base_id: str | None = None, window: int = 5) -> dict[str, Any]:
        """Deterministic regression comparison using outcomes from recent executions."""
        window = max(2, min(int(window), MAX_WINDOW))
        conn = connect(self.db_path)
        try:
            target = conn.execute("SELECT * FROM executions WHERE id = ?", (target_id,)).fetchone()
            if target is None:
                raise HistoryError("target execution not found")
            key = (str(target["started_at"] or ""), str(target["id"]))
            rows = conn.execute(
                "SELECT * FROM executions WHERE project_id = ? ORDER BY started_at DESC, id DESC",
                (target["project_id"],),
            ).fetchall()
            # Deterministic prefix up to and including target, oldest first.
            upto = [r for r in reversed(rows) if (str(r["started_at"] or ""), str(r["id"])) <= key]
            window_rows = upto[-window:]
            if base_id is not None:
                base = conn.execute("SELECT * FROM executions WHERE id = ?", (base_id,)).fetchone()
                if base is None:
                    raise HistoryError("baseline execution not found")
                if base["project_id"] != target["project_id"]:
                    raise HistoryError("baseline and target must belong to the same project")
            else:
                base = window_rows[-2] if len(window_rows) >= 2 else None
        finally:
            conn.close()

        series: dict[str, list[dict[str, str]]] = {}
        incomplete_executions: list[str] = []
        for row in window_rows:
            outcomes = _outcomes(row)
            if not outcomes:
                incomplete_executions.append(row["id"])
            for test_id, status in outcomes.items():
                series.setdefault(test_id, []).append({"execution_id": row["id"], "status": status})
        base_outcomes = _outcomes(base) if base is not None else {}
        target_outcomes = _outcomes(target)
        if not target_outcomes and target["id"] not in incomplete_executions:
            incomplete_executions.append(target["id"])

        classifications: list[dict[str, Any]] = []
        incomplete_tests: list[str] = []
        counts = {k: 0 for k in ("new_fail", "fixed", "persistent", "flaky_candidate")}
        unchanged = 0
        for test_id in sorted(series):
            hist = series[test_id]
            flips = sum(1 for a, b in pairwise(hist) if a["status"] != b["status"])
            b = base_outcomes.get(test_id)
            t = target_outcomes.get(test_id)
            label: str | None = None
            if flips > 1:
                label = "flaky_candidate"
            elif b is None or t is None:
                incomplete_tests.append(test_id)
            elif b == "fail" and t == "fail":
                label = "persistent"
            elif b == "fail" and t == "pass":
                label = "fixed"
            elif b == "pass" and t == "fail":
                label = "new_fail"
            else:
                unchanged += 1
            if label:
                counts[label] += 1
                classifications.append(
                    {
                        "test_id": test_id,
                        "classification": label,
                        "baseline_status": b,
                        "target_status": t,
                        "flips": flips,
                        "sample_size": len(hist),
                        "history": hist,
                    }
                )
        # Tests in target but not in window series (e.g. window=1) are still honest evidence.
        for test_id in sorted(set(target_outcomes) - set(series)):
            if test_id not in incomplete_tests:
                incomplete_tests.append(test_id)

        return {
            "target": _row_brief(target),
            "baseline": _row_brief(base) if base is not None else None,
            "window": [_row_brief(r) for r in window_rows],
            "window_size": len(window_rows),
            "definitions": DEFINITIONS,
            "classifications": classifications,
            "counts": counts,
            "unchanged": unchanged,
            "incomplete_executions": incomplete_executions,
            "incomplete_tests": incomplete_tests,
            "evidence_complete": not incomplete_executions and not incomplete_tests and bool(base_outcomes),
            "deterministic": True,
        }
