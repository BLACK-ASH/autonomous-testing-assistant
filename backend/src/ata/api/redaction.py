"""Response-boundary redaction: last line of defense for DB/FS-sourced API data."""

from __future__ import annotations

from typing import Any

from fastapi import Request

from ata.core.logging.redaction import redact_event_dict


def redact_response(data: Any, request: Request) -> Any:
    """Apply built-in plus configured extra-key redaction before serialization."""
    extras = tuple(getattr(request.app.state.settings, "redaction_extra_keys", ()))
    return redact_event_dict({"v": data}, extras)["v"]
