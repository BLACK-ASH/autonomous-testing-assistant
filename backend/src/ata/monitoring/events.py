"""Unified Monitoring Event Protocol v2, redaction, and backend log normalization."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from ata.core.logging.redaction import redact_event_dict, redact_multiline, redact_text
from ata.execution.evidence import MAX_MESSAGE_BYTES, MAX_PAYLOAD_BYTES, SEVERITIES, SOURCES
from ata.execution.stacktrace import parse_stack_trace

MONITORING_SCHEMA_VERSION = "2.0"
EVENT_TYPES: tuple[str, ...] = (
    "source_change",
    "backend_log",
    "http_exchange",
    "browser_console",
    "browser_page_error",
)
MONITOR_SOURCES: tuple[str, ...] = (
    "source_change",
    "backend_log",
    "http_exchange",
    "browser",
)
EVENT_SOURCES: tuple[str, ...] = ("browser", "api", "backend", "system")

_ISO_PREFIX_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+"
)
_CORR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TEXT_CORR_RE = re.compile(
    r"(?:correlation[_-]?id|request[_-]?id)[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9][A-Za-z0-9_.:-]{7,127})",
    re.IGNORECASE,
)
_ERROR_LINE_RE = re.compile(r"\b(Traceback|[A-Za-z_$][\w$]*(?:Error|Exception)|panic:)\b")
_FRAME_LINE_RE = re.compile(r"^\s*(?:at\s+|File\s+\")")

_LEVEL_MAP = {
    "TRACE": "DEBUG",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "LOG": "INFO",
    "WARN": "WARNING",
    "WARNING": "WARNING",
    "ERROR": "ERROR",
    "ERR": "ERROR",
    "CRIT": "CRITICAL",
    "CRITICAL": "CRITICAL",
    "FATAL": "CRITICAL",
}
_PY_LEVELS = {10: "DEBUG", 20: "INFO", 30: "WARNING", 40: "ERROR", 50: "CRITICAL"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _truncate(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _level(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        for threshold in (50, 40, 30, 20, 10):
            if value >= threshold:
                return _PY_LEVELS[threshold]
        return "DEBUG"
    if value is None:
        return None
    return _LEVEL_MAP.get(str(value).strip().upper())


def window_correlation(monitoring_id: str, ts: str | None = None, *, window_s: float = 2.0) -> str:
    """Deterministic correlation bucket shared by related events close in time."""
    epoch = time.time()
    if ts:
        try:
            epoch = datetime.fromisoformat(str(ts)).timestamp()
        except ValueError:
            pass
    digest = sha256(f"{monitoring_id}:{int(epoch // max(0.1, window_s))}".encode()).hexdigest()[:12]
    return f"corr_{digest}"


def build_event(
    *,
    event_type: str,
    monitoring_id: str,
    project_id: str,
    source: str,
    kind: str,
    severity: str,
    message: str,
    correlation_id: str,
    ts: str | None = None,
    file: str | None = None,
    line: int | None = None,
    stack_trace: str | None = None,
    payload: dict[str, Any] | None = None,
    extra_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build a redacted, size-bounded Protocol v2 event ready to persist and stream."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unsupported monitoring event_type '{event_type}'")
    if source not in SOURCES or source == "project_test":
        raise ValueError(f"unsupported monitoring source '{source}'")
    if severity not in SEVERITIES:
        severity = "INFO"
    safe_payload = redact_event_dict({"p": payload or {}}, extra_keys)["p"]
    if not isinstance(safe_payload, dict):
        safe_payload = {"value": safe_payload}
    raw_payload = json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":"))
    if len(raw_payload.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        safe_payload = {
            "truncated": True,
            "preview": _truncate(redact_multiline(raw_payload, extra_keys), 8192),
        }
    safe_stack = _truncate(redact_multiline(stack_trace, extra_keys), 32768) if stack_trace else None
    event = {
        "schema_version": MONITORING_SCHEMA_VERSION,
        "id": f"mevt_{uuid4().hex[:16]}",
        "event_type": event_type,
        "kind": kind,
        "ts": ts or _now(),
        "monitoring_id": monitoring_id,
        "project_id": project_id,
        "source": source,
        "correlation_id": correlation_id if _CORR_RE.match(str(correlation_id or "")) else window_correlation(monitoring_id, ts),
        "severity": severity,
        "message": _truncate(redact_multiline(str(message or ""), extra_keys), MAX_MESSAGE_BYTES),
        "file": _truncate(redact_text(str(file)), 1024) if file else None,
        "line": int(line) if isinstance(line, int) and not isinstance(line, bool) else None,
        "stack_trace": safe_stack,
        "payload": safe_payload,
    }
    return redact_event_dict(event, extra_keys)


class BackendLogNormalizer:
    """Normalizes plain-text and JSON stdout/stderr lines, grouping stack frames by correlation."""

    def __init__(self) -> None:
        self._last_corr: str | None = None

    def feed(self, stream: str, raw_line: str, fallback_corr: str | None = None) -> dict[str, Any] | None:
        line = str(raw_line or "").rstrip("\r\n")
        if not line.strip():
            return None
        line = line[:16384]
        stream = stream if stream in ("stdout", "stderr") else "stdout"
        ts: str | None = None
        m_ts = _ISO_PREFIX_RE.match(line)
        text = line
        if m_ts:
            ts = m_ts.group(1).replace(" ", "T", 1)
            text = line[m_ts.end() :]

        severity: str | None = None
        corr: str | None = None
        payload: dict[str, Any] = {"stream": stream}
        message = text

        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                severity = _level(obj.get("level", obj.get("severity"))) or _level(obj.get("lvl"))
                msg = obj.get("message", obj.get("msg"))
                message = str(msg) if msg is not None else text
                for k in ("correlation_id", "correlationId", "request_id", "requestId"):
                    v = obj.get(k)
                    if isinstance(v, str) and _CORR_RE.match(v):
                        corr = v
                        break
                for k in ("timestamp", "time", "ts"):
                    v = obj.get(k)
                    if ts is None and isinstance(v, str) and len(v) >= 19 and _ISO_PREFIX_RE.match(v + " "):
                        ts = v
                skip = {"level", "severity", "lvl", "message", "msg", "correlation_id", "correlationId", "request_id", "requestId", "timestamp", "time", "ts"}
                payload["fields"] = {k: v for k, v in obj.items() if k not in skip}
                payload["structured"] = True

        if corr is None:
            m_c = _TEXT_CORR_RE.search(text)
            if m_c:
                corr = m_c.group(1)
        if severity is None:
            upper = text.upper()
            if "CRITICAL" in upper or "FATAL" in upper:
                severity = "CRITICAL"
            elif _ERROR_LINE_RE.search(text) or re.search(r"\b(ERROR|ERR)\b", upper) or re.search(r"\b(ERROR|ERR)\b", upper):
                severity = "ERROR"
            elif re.search(r"\b(WARN|WARNING)\b", upper):
                severity = "WARNING"
            else:
                severity = "INFO" if stream == "stdout" else "WARNING"

        frames = parse_stack_trace(text, max_frames=10)
        is_frame_line = bool(frames) and bool(_FRAME_LINE_RE.match(text)) and severity not in ("ERROR", "CRITICAL")
        stack_trace: str | None = None
        if is_frame_line:
            kind = "stack_trace"
            severity = "ERROR"
            corr = corr or self._last_corr or fallback_corr
            stack_trace = text
            payload["frames"] = frames
        else:
            is_error = severity in ("ERROR", "CRITICAL")
            kind = "error" if is_error else ("stderr" if stream == "stderr" else "stdout")
            if frames:
                stack_trace = text
                payload["frames"] = frames
            if is_error:
                self._last_corr = corr or fallback_corr or f"corr_{uuid4().hex[:12]}"
                corr = corr or self._last_corr
            elif corr:
                self._last_corr = corr
            elif self._last_corr and severity in ("ERROR", "CRITICAL"):
                corr = self._last_corr

        corr = corr or fallback_corr or f"corr_{uuid4().hex[:12]}"
        return {
            "kind": kind,
            "severity": severity,
            "message": message,
            "ts": ts,
            "correlation_id": corr,
            "stack_trace": stack_trace,
            "payload": payload,
        }


def read_new_json_lines(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """Read complete newline-terminated JSON objects from byte offset, tolerating partial writes."""
    try:
        with path.open("rb") as f:
            f.seek(max(0, offset))
            data = f.read()
    except OSError:
        return [], offset
    last_nl = data.rfind(b"\n")
    if last_nl < 0:
        return [], offset
    chunk = data[: last_nl + 1]
    new_offset = max(0, offset) + last_nl + 1
    out: list[dict[str, Any]] = []
    for raw in chunk.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out, new_offset
