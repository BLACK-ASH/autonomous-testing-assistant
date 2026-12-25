from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from ata.localization.service import LocalizationService

from ..redaction import redact_response

router = APIRouter(prefix="/api/errors", tags=["errors"])


@router.get("")
async def list_errors(request: Request, execution_id: str | None = None, project_id: str | None = None, limit: int = 200, include_correlation: bool = False) -> dict[str, Any]:
    orch = request.app.state.execution_orchestrator
    items = orch.evidence.list_errors(execution_id=execution_id, project_id=project_id, limit=limit)
    if include_correlation and execution_id:
        corr = LocalizationService(orch.db_path).list_correlations_for_evidence(execution_id)
        for item in items:
            item["correlations"] = corr.get(item["id"], [])
    return redact_response({"items": items}, request)
