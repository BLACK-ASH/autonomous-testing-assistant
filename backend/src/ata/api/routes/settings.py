"""Local Settings interface: validated ports, redaction, retention, runner limits."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ata.core.config.settings import public_settings, save_settings, validate_settings_patch
from ata.core.logging.logger import configure_logging

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("")
async def get_settings_view(request: Request) -> dict[str, Any]:
    return {"settings": public_settings(request.app.state.settings)}


@router.put("")
async def update_settings(body: dict[str, Any], request: Request) -> dict[str, Any]:
    current = request.app.state.settings
    try:
        updated = validate_settings_patch(current, body)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    save_settings(updated)
    configure_logging(
        log_dir=updated.log_dir,
        level=updated.log_level,
        max_bytes=updated.log_max_bytes,
        backup_count=updated.log_backup_count,
        extra_redaction_keys=tuple(updated.redaction_extra_keys),
    )
    request.app.state.settings = updated
    broker = getattr(request.app.state, "log_broker", None)
    if broker is not None:
        broker.apply_extra_redaction_keys(tuple(updated.redaction_extra_keys))
    orchestrator = getattr(request.app.state, "execution_orchestrator", None)
    if orchestrator is not None:
        orchestrator.apply_settings(updated)
    return {"settings": public_settings(updated)}
