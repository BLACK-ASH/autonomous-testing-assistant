"""Phase 4: deterministic, redacted evidence bundles in JSON, HTML, and CSV."""

from __future__ import annotations

import copy
import csv
import hashlib
import html
import io
import json
import platform
import re
import sqlite3
from pathlib import Path
from typing import Any

from ata import __version__
from ata.core.db.schema import SCHEMA_VERSION
from ata.core.logging.redaction import redact_event_dict
from ata.history.service import HistoryService

FORMATS = frozenset({"json", "html", "csv"})
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
MAX_PREVIEW_BYTES = 4096


class ExportError(ValueError):
    """Export could not be completed safely."""


def _safe_id(value: str) -> str:
    s = str(value)
    if not _SAFE_NAME_RE.fullmatch(s) or ".." in s or s in {".", ".."}:
        raise ExportError("invalid execution id")
    return s


def _loads(raw: Any, fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw else fallback
    except (TypeError, ValueError):
        return fallback


def _rows(conn: sqlite3.Connection, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _redact(obj: Any, extras: tuple[str, ...]) -> Any:
    return redact_event_dict({"v": obj}, extras)["v"]


def build_bundle(
    db_path: Path,
    runs_dir: Path,
    execution_id: str,
    *,
    extra_redaction_keys: tuple[str, ...] | list[str] = (),
    max_export_bytes: int = 10_000_000,
) -> dict[str, Any]:
    """Build a canonical, redacted, reproducible bundle for one execution."""
    exec_id = _safe_id(execution_id)
    extras = tuple(extra_redaction_keys or ())
    history = HistoryService(db_path)
    execution = history.get_execution(exec_id)
    summary = execution.get("summary", {})
    if not isinstance(summary, dict):
        summary = {}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        evidence = _rows(
            conn,
            "SELECT id, execution_id, test_id, correlation_id, source, kind, severity, message, ts, "
            "file, line, stack_trace, payload_json, artifact_path FROM evidence WHERE execution_id = ? "
            "ORDER BY ts, id",
            (exec_id,),
        )
        correlations = _rows(
            conn,
            "SELECT id, execution_id, evidence_id, kind, confidence, summary, source_file_id, symbol_id, "
            "surface_id, payload_json, created_at FROM correlations WHERE execution_id = ? ORDER BY id",
            (exec_id,),
        )
        loc = conn.execute("SELECT * FROM localization_runs WHERE execution_id = ?", (exec_id,)).fetchone()
        suspects = _rows(
            conn,
            "SELECT id, rank, score, score_components_json, file_path, line_start, line_end, symbol_name, "
            "explanation_text, confidence, evidence_links_json FROM suspects WHERE execution_id = ? ORDER BY rank, id",
            (exec_id,),
        )
        exec_logs = _rows(
            conn,
            "SELECT ts, severity, component, event_type, message, payload_json FROM logs "
            "WHERE execution_id = ? ORDER BY ts, id LIMIT 500",
            (exec_id,),
        )
    finally:
        conn.close()

    for item in evidence:
        item["payload"] = _loads(item.pop("payload_json", "{}"), {})
        item["artifact"] = Path(str(item.get("artifact_path") or "")).name or None
        item.pop("artifact_path", None)
    for item in correlations:
        item["payload"] = _loads(item.pop("payload_json", "{}"), {})
    for item in suspects:
        item["score_components"] = _loads(item.pop("score_components_json", "{}"), {})
        item["evidence_links"] = _loads(item.pop("evidence_links_json", "[]"), [])
    for item in exec_logs:
        item["payload"] = _loads(item.pop("payload_json", "{}"), {})

    missing: list[str] = []
    artifacts: list[dict[str, Any]] = []
    run_dir = runs_dir / exec_id
    art_dir = run_dir / "artifacts"
    if not run_dir.is_dir():
        missing.append("execution workspace directory unavailable")
        missing.append("artifacts directory unavailable")
    elif not art_dir.is_dir():
        missing.append("artifacts directory unavailable")
    else:
        for p in sorted(art_dir.iterdir(), key=lambda x: x.name):
            if p.is_symlink() or not p.is_file():
                missing.append(f"skipping non-regular artifact: {p.name}")
                continue
            data = p.read_bytes()[:MAX_PREVIEW_BYTES]
            artifacts.append(
                {
                    "name": p.name,
                    "size_bytes": p.stat().st_size,
                    "sha256_prefix": hashlib.sha256(data).hexdigest()[:16],
                }
            )
    if not evidence:
        missing.append("no evidence rows recorded")
    if not summary.get("results"):
        missing.append("no test results recorded")

    core: dict[str, Any] = {
        "bundle_version": "1",
        "schema_version": SCHEMA_VERSION,
        "ata_version": __version__,
        "execution": {
            "id": execution["id"],
            "project_id": execution["project_id"],
            "status": execution["status"],
            "trigger": execution["trigger"],
            "started_at": execution["started_at"],
            "finished_at": execution["finished_at"],
            "tests_total": execution["tests_total"],
            "tests_passed": execution["tests_passed"],
            "tests_failed": execution["tests_failed"],
        },
        "snapshot": {
            "commit_hash": summary.get("commit_hash"),
            "profile_id": summary.get("profile_id"),
            "source_index_hash": summary.get("source_index_hash") or summary.get("workspace_source_hash_before"),
            "original_project_unchanged": summary.get("original_project_unchanged"),
            "test_spec": [
                {"test_id": r.get("test_id"), "kind": r.get("kind"), "status": r.get("status")}
                for r in summary.get("results", [])
                if isinstance(r, dict)
            ],
            "config": execution.get("config_snapshot", {}),
            "tool_versions": {"python": platform.python_version(), "ata": __version__, "schema": SCHEMA_VERSION},
        },
        "results": summary.get("results", []),
        "errors": copy.deepcopy([e for e in evidence if str(e.get("severity", "")).upper() in {"ERROR", "CRITICAL"}]),
        "evidence": evidence,
        "correlations": correlations,
        "localization": {"run": dict(loc) if loc else None, "suspects": suspects},
        "logs": exec_logs,
        "artifacts": artifacts,
        "missing_evidence": missing,
        "redaction": {"applied": True, "extra_keys_count": len(extras)},
    }
    core = _redact(core, extras)
    canonical = json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(canonical) > max_export_bytes:
        raise ExportError("evidence bundle exceeds configured export size limit")
    bundle_id = hashlib.sha256(canonical).hexdigest()[:16]
    return {"bundle_id": bundle_id, **core}


def render_json(bundle: dict[str, Any]) -> bytes:
    return (json.dumps(bundle, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "<p class='empty'>None recorded</p>"
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def render_html(bundle: dict[str, Any]) -> bytes:
    """Self-contained HTML report: no external links, scripts, styles, or assets."""
    ex = bundle["execution"]
    snap = bundle["snapshot"]
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<title>ATA Evidence Bundle</title>",
        (
            "<style>body{font-family:system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#0f172a}"
            "h1,h2{color:#1e293b}table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:0.9rem}"
            "th,td{border:1px solid #cbd5e1;padding:0.4rem 0.6rem;text-align:left;vertical-align:top;word-break:break-word}"
            "th{background:#f1f5f9}.empty{color:#64748b}code{background:#f1f5f9;padding:0.1rem 0.3rem}</style>"
        ),
        "</head><body>",
        f"<h1>ATA Evidence Bundle — {_esc(ex['id'])}</h1>",
        (
            f"<p>Bundle <code>{_esc(bundle['bundle_id'])}</code> · status <strong>{_esc(ex['status'])}</strong> "
            f"· project <code>{_esc(ex['project_id'])}</code> · started {_esc(ex['started_at'])} · finished {_esc(ex['finished_at'])}</p>"
        ),
        "<h2>Reproducibility snapshot</h2>",
        _table(
            ["Field", "Value"],
            [
                ["Commit", snap.get("commit_hash")],
                ["Profile", snap.get("profile_id")],
                ["Source index hash", snap.get("source_index_hash")],
                ["Original project unchanged", snap.get("original_project_unchanged")],
                ["ATA version", bundle.get("ata_version")],
                ["Schema version", bundle.get("schema_version")],
                ["Redacted config", json.dumps(snap.get("config", {}), sort_keys=True)],
            ],
        ),
        "<h2>Test results</h2>",
        _table(
            ["Test", "Kind", "Status", "Error", "Duration (ms)"],
            [[r.get("test_id"), r.get("kind"), r.get("status"), r.get("error"), r.get("duration_ms")] for r in bundle["results"]],
        ),
        "<h2>Evidence &amp; errors</h2>",
        _table(
            ["Time", "Severity", "Source", "Kind", "Test", "Message", "Artifact"],
            [[e.get("ts"), e.get("severity"), e.get("source"), e.get("kind"), e.get("test_id"), e.get("message"), e.get("artifact")] for e in bundle["evidence"]],
        ),
        "<h2>Correlations</h2>",
        _table(
            ["ID", "Kind", "Confidence", "Summary"],
            [[c.get("id"), c.get("kind"), c.get("confidence"), c.get("summary")] for c in bundle["correlations"]],
        ),
        "<h2>Localization suspects</h2>",
        _table(
            ["Rank", "Score", "File", "Symbol", "Confidence", "Explanation"],
            [[s.get("rank"), s.get("score"), s.get("file_path"), s.get("symbol_name"), s.get("confidence"), s.get("explanation_text")] for s in bundle["localization"]["suspects"]],
        ),
        "<h2>Artifacts</h2>",
        _table(["Name", "Size (bytes)", "SHA-256 prefix"], [[a["name"], a["size_bytes"], a["sha256_prefix"]] for a in bundle["artifacts"]]),
        "<h2>Missing evidence</h2>",
        "<ul>" + "".join(f"<li>{_esc(m)}</li>" for m in bundle["missing_evidence"]) + "</ul>" if bundle["missing_evidence"] else "<p class='empty'>None</p>",
        "<p>Secrets and configured sensitive keys are redacted before export.</p></body></html>\n",
    ]
    return "".join(parts).encode("utf-8")


def render_csv(bundle: dict[str, Any]) -> bytes:
    """Flat, deterministic, redacted CSV covering all evidence categories."""
    ex_id = bundle["execution"]["id"]
    rows: list[dict[str, Any]] = []

    def add(record_type: str, *, test_id: Any = "", key: Any = "", status: Any = "", severity: Any = "", value: Any = "", timestamp: Any = "") -> None:
        rows.append(
            {
                "record_type": record_type,
                "execution_id": ex_id,
                "test_id": test_id or "",
                "key": key or "",
                "status": status or "",
                "severity": severity or "",
                "value": value if value is not None else "",
                "timestamp": timestamp or "",
            }
        )

    for field, value in bundle["snapshot"].items():
        add("snapshot", key=field, value=json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
    for r in bundle["results"]:
        add("test_result", test_id=r.get("test_id"), key=r.get("kind"), status=r.get("status"), value=r.get("error") or "")
    for e in bundle["evidence"]:
        add("evidence", test_id=e.get("test_id"), key=e.get("kind"), severity=e.get("severity"), value=e.get("message") or json.dumps(e.get("payload", {}), sort_keys=True), timestamp=e.get("ts"))
    for c in bundle["correlations"]:
        add("correlation", key=c.get("kind"), status=c.get("confidence"), value=c.get("summary"), timestamp=c.get("created_at"))
    for s in bundle["localization"]["suspects"]:
        add("suspect", key=s.get("file_path"), status=s.get("rank"), severity=s.get("confidence"), value=s.get("explanation_text"))
    for a in bundle["artifacts"]:
        add("artifact", key=a["name"], value=f"{a['size_bytes']} bytes sha256:{a['sha256_prefix']}")
    for m in bundle["missing_evidence"]:
        add("missing_evidence", value=m)
    rows.sort(key=lambda r: (r["record_type"], r["test_id"], r["key"], r["timestamp"], r["value"]))
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=["record_type", "execution_id", "test_id", "key", "status", "severity", "value", "timestamp"], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def render(format_name: str, bundle: dict[str, Any]) -> bytes:
    if format_name == "json":
        return render_json(bundle)
    if format_name == "html":
        return render_html(bundle)
    if format_name == "csv":
        return render_csv(bundle)
    raise ExportError(f"unsupported export format: {format_name}")
