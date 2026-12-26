"""Normalized evidence schema and SQLite/FS storage (redacted before persistence)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.core.db import db_session
from ata.core.logging.redaction import redact_event_dict, redact_multiline
from ata.execution.stacktrace import parse_stack_trace

SOURCES = frozenset({"browser", "api", "backend", "project_test", "system"})
KINDS = frozenset(
    {
        "console_error",
        "page_error",
        "network_request",
        "network_response",
        "http_exchange",
        "stdout",
        "stderr",
        "error",
        "stack_trace",
        "artifact",
        "status",
        "progress",
    }
)
SEVERITIES = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
ERROR_KINDS = frozenset({"console_error", "page_error", "error", "stack_trace"})
MAX_MESSAGE_BYTES = 8_192
MAX_ARTIFACT_BYTES = 2_000_000
MAX_PAYLOAD_BYTES = 65_536
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _truncate(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", errors="ignore") + "…[truncated]"


_FRAME_LINE_RE = re.compile(r"^\s*(?:at\s+|File\s+\")")


def _stack_from_message(message: str) -> str | None:
    """Recover stack frames embedded in redacted stdout/stderr messages."""
    lines = [line for line in message.splitlines() if _FRAME_LINE_RE.match(line)]
    return "\n".join(lines[:50]) or None


def normalize_evidence(event: dict[str, Any], *, execution_id: str, test_id: str | None = None) -> dict[str, Any]:
    """Validate, normalize, and redact an evidence record before persistence/streaming."""
    event = dict(event)
    if not event.get("execution_id") and event.get("executionId"):
        event["execution_id"] = event["executionId"]
    if not event.get("test_id") and event.get("testId"):
        event["test_id"] = event["testId"]
    if not event.get("stack_trace") and isinstance(event.get("payload"), dict):
        stack_from_payload = event["payload"].get("stack_trace")
        if isinstance(stack_from_payload, str):
            event["stack_trace"] = stack_from_payload
    source = str(event.get("source", "system"))
    kind = str(event.get("kind", "log"))
    if source not in SOURCES:
        source = "system"
    if kind not in KINDS:
        kind = "error" if str(event.get("severity", "")).upper() in {"ERROR", "CRITICAL"} else "stdout"
    severity = str(event.get("severity", "INFO")).upper()
    if severity not in SEVERITIES:
        severity = "INFO"
    redacted = redact_event_dict(dict(event))
    message = _truncate(str(redacted.get("message", "")), MAX_MESSAGE_BYTES)
    stack = redacted.get("stack_trace") or _stack_from_message(message)
    stack_text = _truncate(str(stack), MAX_MESSAGE_BYTES) if stack else None
    payload = redacted.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {"value": payload}
    payload_json = _json(payload)
    if len(payload_json.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        payload = {"truncated": True, "preview": payload_json[:1000]}
    tid = event.get("test_id") or test_id
    tid = str(tid) if tid else None
    correlation = str(event.get("correlation_id") or (f"{execution_id}:{tid}" if tid else execution_id))
    file_val = redacted.get("file")
    line_val = redacted.get("line")
    return {
        "id": str(event.get("id") or f"evd_{uuid4().hex[:16]}"),
        "execution_id": execution_id,
        "test_id": tid,
        "correlation_id": correlation,
        "source": source,
        "kind": kind,
        "severity": severity,
        "message": message,
        "ts": str(event.get("ts") or _now()),
        "file": str(file_val) if file_val is not None else None,
        "line": int(line_val) if isinstance(line_val, int) or (isinstance(line_val, str) and line_val.isdigit()) else None,
        "stack_trace": stack_text,
        "frames": parse_stack_trace(stack_text) if stack_text else [],
        "payload": payload,
        "artifact_path": redacted.get("artifact_path"),
    }


class EvidenceStore:
    def __init__(self, db_path: Path, runs_dir: Path) -> None:
        self.db_path = db_path
        self.runs_dir = runs_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def add(self, event: dict[str, Any], *, test_id: str | None = None) -> dict[str, Any]:
        rec = normalize_evidence(event, execution_id=str(event.get("execution_id") or event.get("executionId") or ""), test_id=test_id)
        rows = (
            rec["id"],
            rec["execution_id"],
            rec["test_id"],
            rec["correlation_id"],
            rec["source"],
            rec["kind"],
            rec["severity"],
            rec["message"],
            rec["ts"],
            rec["file"],
            rec["line"],
            rec["stack_trace"],
            _json(rec["payload"]),
            rec["artifact_path"],
        )
        with db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO evidence(
                    id,execution_id,test_id,correlation_id,source,kind,severity,message,ts,
                    file,line,stack_trace,payload_json,artifact_path
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )
        return rec

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        d["frames"] = parse_stack_trace(d.get("stack_trace")) if d.get("stack_trace") else []
        return d

    def list_for_execution(
        self,
        execution_id: str,
        *,
        source: str | None = None,
        severity: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        clauses = ["execution_id=?"]
        params: list[Any] = [execution_id]
        if source:
            clauses.append("source=?")
            params.append(source)
        if severity:
            clauses.append("severity=?")
            params.append(severity.upper())
        params.append(max(1, min(limit, 2000)))
        sql = (
            "SELECT * FROM evidence WHERE " + " AND ".join(clauses) + " ORDER BY ts ASC, rowid ASC LIMIT ?"
        )
        with db_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def list_errors(
        self,
        *,
        execution_id: str | None = None,
        project_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = [
            "e.severity IN ('ERROR','CRITICAL') OR e.kind IN ('console_error','page_error','error','stack_trace')"
        ]
        params: list[Any] = []
        if execution_id:
            clauses.append("e.execution_id=?")
            params.append(execution_id)
        if project_id:
            clauses.append("x.project_id=?")
            params.append(project_id)
        params.append(max(1, min(limit, 1000)))
        sql = (
            "SELECT e.* FROM evidence e LEFT JOIN executions x ON x.id=e.execution_id "
            "WHERE (" + " AND ".join([clauses[0]]) + ")"
            + "".join(f" AND {c}" for c in clauses[1:])
            + " ORDER BY e.ts DESC, e.rowid DESC LIMIT ?"
        )
        with db_session(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def _run_dir(self, execution_id: str) -> Path | None:
        if not _SAFE_ID_RE.fullmatch(execution_id) or execution_id in {".", ".."}:
            return None
        base = (self.runs_dir / execution_id).resolve()
        if not base.is_relative_to(self.runs_dir.resolve()):
            return None
        return base

    def save_artifact(self, execution_id: str, rel_path: str, content: bytes | str) -> str:
        run_dir = self._run_dir(execution_id)
        if run_dir is None:
            raise ValueError("invalid execution_id")
        rel = rel_path.replace("\\", "/")
        if not _SAFE_ID_RE.fullmatch(rel.replace("/", "")) or ".." in rel.split("/"):
            raise ValueError("unsafe artifact path")
        artifacts_root = (run_dir / "artifacts").resolve()
        target = (artifacts_root / rel.lstrip("/")).resolve()
        if not target.is_relative_to(artifacts_root):
            raise ValueError("unsafe artifact path")
        text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
        safe = redact_multiline(_truncate(text, MAX_ARTIFACT_BYTES))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(safe, encoding="utf-8")
        return "artifacts/" + rel.lstrip("/")

    def resolve_artifact(self, execution_id: str, artifact_path: str) -> Path | None:
        run_dir = self._run_dir(execution_id)
        if run_dir is None:
            return None
        rel = artifact_path.replace("\\", "/")
        rel = rel.removeprefix("artifacts/")
        if not rel or ".." in rel.split("/") or rel.startswith("/"):
            return None
        artifacts_root = (run_dir / "artifacts").resolve()
        target = (artifacts_root / rel).resolve()
        if not target.is_relative_to(artifacts_root) or not target.is_file():
            return None
        return target
