"""structlog setup with shared schema + redaction + rotation.

Shared fields: timestamp, severity, component, log_scope(system|project_execution),
project_id, execution_id, test_id, correlation_id, event/message, error fields.
"""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path
from typing import Any

import structlog

from .redaction import redact_event_dict, redact_text

_SHARED_FIELDS = (
    "timestamp",
    "severity",
    "component",
    "log_scope",
    "project_id",
    "execution_id",
    "test_id",
    "correlation_id",
    "event",
    "error_type",
    "stack_trace",
    "file",
    "line",
)

_CONFIGURED = False


def configure_logging(
    *,
    log_dir: Path,
    level: str = "INFO",
    max_bytes: int = 5_000_000,
    backup_count: int = 5,
    stream: Any = None,
    extra_redaction_keys: tuple[str, ...] = (),
) -> None:
    """Configure stdlib logging + structlog."""
    extras = tuple(extra_redaction_keys)

    def redact_processor(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        redacted = redact_event_dict(event_dict, extras)
        # Defense-in-depth for formatted exception/stack fields.
        for key in ("exception", "stack", "stack_trace", "error"):
            val = redacted.get(key)
            if isinstance(val, str):
                redacted[key] = redact_text(val, extras)
        return redacted
    global _CONFIGURED
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.jsonl"
    level_name = level.upper()
    level_no = getattr(logging, level_name, None)
    if not isinstance(level_no, int):
        raise TypeError(f"invalid log level: {level}")
    if max_bytes < 1024:
        raise ValueError("max_bytes too small")
    if backup_count < 1:
        raise ValueError("backup_count must be >= 1")

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level_no)

    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(file_handler)

    if stream is not None:
        console = logging.StreamHandler(stream)
        console.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(console)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="timestamp"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            redact_processor,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level_no),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )
    _CONFIGURED = True


def reset_logging() -> None:
    """Test helper: clear handlers/config so configure_logging can re-run."""
    global _CONFIGURED
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except OSError:
            pass
    structlog.reset_defaults()
    _CONFIGURED = False


def get_logger(
    component: str, *, log_scope: str = "system", **initial: Any
) -> structlog.stdlib.BoundLogger:
    base: dict[str, Any] = {"component": component, "log_scope": log_scope}
    for k in ("project_id", "execution_id", "test_id", "correlation_id"):
        if k in initial:
            base[k] = initial[k]
    return structlog.get_logger().bind(**base)


def bind_context(**fields: Any) -> None:
    allowed = {k: v for k, v in fields.items() if k in _SHARED_FIELDS}
    if allowed:
        structlog.contextvars.bind_contextvars(**allowed)


def clear_context() -> None:
    structlog.contextvars.clear_contextvars()
