"""Phase 9 development-time monitoring endpoints (authenticated, loopback-only)."""

from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ata.core.logging.broker import sse_format
from ata.monitoring.events import EVENT_SOURCES, EVENT_TYPES
from ata.projects import adapters
from ata.projects.adapters.contract import CapabilityNotSupportedError
from ata.projects.paths import PathPolicyError

from ..redaction import redact_response

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])

_HEARTBEAT_SECONDS = 15
_SAFE_FILTER_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_STATUSES = frozenset({"starting", "running", "stopping", "stopped", "failed"})


class MonitorStartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1, max_length=128)
    mode: Literal["managed", "attached"] = "managed"
    base_url: str | None = Field(default=None, max_length=500)
    sources: list[str] | None = Field(default=None, max_length=8)


class ReanalyzeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1, max_length=128)


def _service(request: Request) -> Any:
    return request.app.state.monitoring_service


def _check_id_filter(value: str | None, name: str) -> str | None:
    if value is not None and not _SAFE_FILTER_RE.match(value):
        raise HTTPException(status_code=400, detail=f"invalid {name} filter")
    return value


def _check_event_type(event_type: str | None) -> str | None:
    if event_type is not None and event_type not in EVENT_TYPES:
        raise HTTPException(status_code=400, detail="unknown event_type filter")
    return event_type


def _check_source(source: str | None) -> str | None:
    if source is not None and source not in EVENT_SOURCES:
        raise HTTPException(status_code=400, detail="unknown source filter")
    return source


def _raise_mapped(exc: Exception) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (CapabilityNotSupportedError, PathPolicyError, ValueError, adapters.CapabilityNotSupportedError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, RuntimeError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise exc


@router.get("/capabilities")
async def monitor_capabilities(request: Request, project_id: str = Query(min_length=1, max_length=128)) -> dict[str, Any]:
    try:
        data = _service(request).capabilities_for_project(project_id)
    except Exception as e:  # noqa: BLE001
        _raise_mapped(e)
    return redact_response(data, request)


@router.post("/sessions")
def start_session(body: MonitorStartBody, request: Request) -> dict[str, Any]:
    try:
        session = _service(request).start_session(
            project_id=body.project_id,
            mode=body.mode,
            base_url=body.base_url,
            sources=body.sources,
        )
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        _raise_mapped(e)
    return redact_response({"monitoring": session}, request)


@router.get("/sessions")
async def list_sessions(
    request: Request,
    project_id: str | None = Query(default=None, max_length=128),
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    if status is not None and status not in _STATUSES:
        raise HTTPException(status_code=400, detail="unknown session status filter")
    items = _service(request).list_sessions(project_id=project_id, status=status, limit=limit)
    return redact_response({"items": items}, request)


@router.get("/sessions/{monitoring_id}")
async def get_session(monitoring_id: str, request: Request) -> dict[str, Any]:
    session = _service(request).get_session(monitoring_id[:129])
    if session is None or len(monitoring_id) > 128:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    return redact_response({"monitoring": session}, request)


@router.post("/sessions/{monitoring_id}/stop")
def stop_session(monitoring_id: str, request: Request) -> dict[str, Any]:
    if len(monitoring_id) > 128:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    session = _service(request).stop_session(monitoring_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    return redact_response({"monitoring": session}, request)


def _events_payload(
    request: Request,
    *,
    project_id: str | None,
    monitoring_id: str | None,
    event_type: str | None,
    source: str | None,
    correlation_id: str | None,
    limit: int,
) -> dict[str, Any]:
    _check_event_type(event_type)
    _check_source(source)
    _check_id_filter(correlation_id, "correlation_id")
    _check_id_filter(project_id, "project_id")
    _check_id_filter(monitoring_id, "monitoring_id")
    svc = _service(request)
    items = svc.list_events(
        project_id=project_id,
        monitoring_id=monitoring_id,
        event_type=event_type,
        source=source,
        correlation_id=correlation_id,
        limit=limit,
    )
    if monitoring_id:
        sess = svc.get_session(monitoring_id)
        dropped = int(sess["dropped_events"]) if sess else 0
    else:
        dropped = sum(int(s["dropped_events"]) for s in svc.list_sessions(project_id=project_id, limit=500))
    return redact_response({"items": items, "dropped_events": dropped}, request)


@router.get("/events")
async def list_events(
    request: Request,
    project_id: str | None = Query(default=None, max_length=128),
    monitoring_id: str | None = Query(default=None, max_length=128),
    event_type: str | None = None,
    source: str | None = None,
    correlation_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return _events_payload(
        request,
        project_id=project_id,
        monitoring_id=monitoring_id,
        event_type=event_type,
        source=source,
        correlation_id=correlation_id,
        limit=limit,
    )


@router.get("/sessions/{monitoring_id}/events")
async def list_session_events(
    monitoring_id: str,
    request: Request,
    event_type: str | None = None,
    source: str | None = None,
    correlation_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return _events_payload(
        request,
        project_id=None,
        monitoring_id=monitoring_id,
        event_type=event_type,
        source=source,
        correlation_id=correlation_id,
        limit=limit,
    )


@router.get("/stale-surfaces")
async def list_stale_surfaces(
    request: Request,
    project_id: str | None = Query(default=None, max_length=128),
    include_resolved: bool = False,
) -> dict[str, Any]:
    items = _service(request).stale_surfaces(project_id, include_resolved=include_resolved)
    return redact_response({"items": items}, request)


@router.post("/reanalyze")
def reanalyze(body: ReanalyzeBody, request: Request) -> dict[str, Any]:
    try:
        result = _service(request).reanalyze(body.project_id)
    except Exception as e:  # noqa: BLE001
        _raise_mapped(e)
    return redact_response(result, request)


@router.get("/stream")
async def stream_monitoring(
    request: Request,
    monitoring_id: str | None = None,
    project_id: str | None = None,
    event_type: str | None = None,
    source: str | None = None,
    correlation_id: str | None = None,
) -> StreamingResponse:
    _check_id_filter(monitoring_id, "monitoring_id")
    _check_id_filter(project_id, "project_id")
    _check_id_filter(correlation_id, "correlation_id")
    _check_event_type(event_type)
    _check_source(source)
    broker = request.app.state.monitoring_broker

    async def gen():
        yield sse_format({"event": "connected", "monitoring_id": monitoring_id}, event_name="monitoring_status")
        try:
            async for item in broker.stream():
                if item.get("schema_version") == "2.0":
                    if monitoring_id and item.get("monitoring_id") != monitoring_id:
                        continue
                    if project_id and item.get("project_id") != project_id:
                        continue
                    if event_type and item.get("event_type") != event_type:
                        continue
                    if source and item.get("source") != source:
                        continue
                    if correlation_id and item.get("correlation_id") != correlation_id:
                        continue
                    yield sse_format(item, event_name="monitoring")
                elif item.get("type") == "monitoring_status":
                    if monitoring_id and item.get("monitoring_id") != monitoring_id:
                        continue
                    if project_id and item.get("project_id") != project_id:
                        continue
                    yield sse_format(item, event_name="monitoring_status")
        except asyncio.CancelledError:
            return

    async def with_heartbeat():
        iterator = gen().__aiter__()
        next_item = asyncio.create_task(iterator.__anext__())
        disconnect = asyncio.create_task(request.is_disconnected())
        try:
            while True:
                done, _ = await asyncio.wait({next_item, disconnect}, timeout=_HEARTBEAT_SECONDS)
                if disconnect in done:
                    if disconnect.result():
                        break
                    disconnect = asyncio.create_task(request.is_disconnected())
                if next_item not in done:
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
            for task in (next_item, disconnect):
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(Exception):
                        await task
            aclose = getattr(iterator, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    return StreamingResponse(
        with_heartbeat(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
