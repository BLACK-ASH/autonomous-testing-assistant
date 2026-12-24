"""Log streaming (SSE) and a dev-only emit endpoint for Phase 0 validation."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ata.core.logging.broker import sse_format
from ata.core.logging.logger import get_logger

router = APIRouter(prefix="/api/logs", tags=["logs"])

_LOG_SCOPE = Literal["system", "project_execution"]
_SEVERITY = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class LogEmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: _SEVERITY = "INFO"
    component: str = Field(default="system", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:-]+$")
    log_scope: _LOG_SCOPE = "system"
    project_id: str | None = Field(default=None, max_length=128)
    execution_id: str | None = Field(default=None, max_length=128)
    test_id: str | None = Field(default=None, max_length=128)
    correlation_id: str | None = Field(default=None, max_length=128)
    message: str = Field(min_length=1, max_length=2000)
    event_type: str = Field(default="log", min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:-]+$")
    payload: dict[str, Any] = Field(default_factory=dict)

    @staticmethod
    def validate_payload_size(payload: dict[str, Any], max_bytes: int) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > max_bytes:
            raise ValueError(f"payload too large ({len(raw)} bytes)")


@router.get("/stream")
async def stream_logs(request: Request) -> StreamingResponse:
    broker = request.app.state.log_broker

    async def gen():
        yield sse_format({"event": "connected", "message": "log stream connected"}, event_name="system")
        try:
            async for item in broker.stream():
                if await request.is_disconnected():
                    break
                yield sse_format(item)
                await asyncio.sleep(0)  # allow disconnect checks under load
        except asyncio.CancelledError:
            return

    async def with_heartbeat():
        iterator = gen().__aiter__()
        next_item = asyncio.create_task(iterator.__anext__())
        try:
            while True:
                done, _ = await asyncio.wait({next_item}, timeout=15)
                if not done:
                    if await request.is_disconnected():
                        next_item.cancel()
                        break
                    yield ": keepalive\n\n"
                    continue
                try:
                    yield next_item.result()
                except StopAsyncIteration:
                    break
                except asyncio.CancelledError:
                    break
                next_item = asyncio.create_task(iterator.__anext__())
        finally:
            if not next_item.done():
                next_item.cancel()
                with contextlib.suppress(Exception):
                    await next_item
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    return StreamingResponse(
        with_heartbeat(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/emit")
async def emit_log(body: LogEmit, request: Request) -> dict[str, Any]:
    """Dev-only validation aid: emit a structured log event to file + SSE."""
    settings = request.app.state.settings
    if not settings.enable_dev_log_emit:
        raise HTTPException(status_code=404, detail="Not found")

    try:
        body.validate_payload_size(body.payload, settings.max_log_emit_bytes)
    except ValueError as e:
        raise HTTPException(status_code=413, detail="Payload too large") from e

    log = get_logger(body.component, log_scope=body.log_scope)
    event = body.model_dump()
    event["event"] = body.event_type
    # Log through structlog (redaction processor applies) AND publish to broker.
    log.info(
        body.message,
        project_id=body.project_id,
        execution_id=body.execution_id,
        test_id=body.test_id,
        correlation_id=body.correlation_id,
        event_type=body.event_type,
        **body.payload,
    )
    await request.app.state.log_broker.publish(event)
    return {"ok": True}
