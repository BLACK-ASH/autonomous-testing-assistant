from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/errors", tags=["errors"])


@router.get("")
async def list_errors(request: Request, execution_id: str | None = None, project_id: str | None = None, limit: int = 200) -> dict[str, Any]:
    orch = request.app.state.execution_orchestrator
    return {"items": orch.evidence.list_errors(execution_id=execution_id, project_id=project_id, limit=limit)}
