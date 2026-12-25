"""Execution history and regression comparison endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from ata.history.service import HistoryService

from ..redaction import redact_response

router = APIRouter(prefix="/api/history", tags=["history"])


def _service(request: Request) -> HistoryService:
    return HistoryService(request.app.state.settings.db_path)


def _handle(exc: Exception) -> HTTPException:
    msg = str(exc)
    status = 404 if "not found" in msg else 400
    return HTTPException(status_code=status, detail=msg)


@router.get("")
async def list_history(
    request: Request,
    project_id: str | None = None,
    status: str | None = None,
    trigger: str | None = None,
    since: str | None = None,
    until: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    try:
        return redact_response(_service(request).list_executions(
            project_id=project_id, status=status, trigger=trigger,
            since=since, until=until, q=q, limit=limit, offset=offset,
        ), request)
    except Exception as e:
        raise _handle(e) from e


@router.get("/regression")
async def regression(
    request: Request,
    target_id: str = Query(min_length=1, max_length=128),
    base_id: str | None = Query(default=None, max_length=128),
    window: int = Query(default=5, ge=2, le=20),
) -> dict[str, Any]:
    try:
        return redact_response(_service(request).compare(target_id, base_id=base_id, window=window), request)
    except Exception as e:
        raise _handle(e) from e


@router.get("/{execution_id}")
async def execution_detail(request: Request, execution_id: str) -> dict[str, Any]:
    try:
        return redact_response(_service(request).get_execution(execution_id), request)
    except Exception as e:
        raise _handle(e) from e
