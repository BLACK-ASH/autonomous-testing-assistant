"""Evidence bundle export and download endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from ata.history.service import HistoryError
from ata.reporting.bundles import FORMATS, ExportError
from ata.reporting.service import ReportService

from ..redaction import redact_response

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _service(request: Request) -> ReportService:
    settings = request.app.state.settings
    return ReportService(settings.db_path, settings.runs_dir)


@router.get("")
async def list_reports(request: Request, execution_id: str | None = Query(default=None, max_length=128)) -> dict[str, Any]:
    return redact_response({"reports": _service(request).list_reports(execution_id)}, request)


@router.post("")
async def create_reports(body: dict[str, Any], request: Request) -> dict[str, Any]:
    execution_id = str(body.get("execution_id") or "")
    formats = body.get("formats", ["json", "html", "csv"])
    if not isinstance(formats, list) or not formats or any(f not in FORMATS for f in formats):
        raise HTTPException(status_code=400, detail="formats must be a non-empty subset of json, html, csv")
    settings = request.app.state.settings
    try:
        reports = _service(request).export(
            execution_id,
            formats,
            extra_redaction_keys=tuple(settings.redaction_extra_keys),
            max_export_bytes=settings.max_export_bytes,
        )
    except (LookupError, HistoryError) as e:
        status = 404 if "not found" in str(e) else 400
        raise HTTPException(status_code=status, detail=str(e)) from e
    except ExportError as e:
        status = 413 if "exceeds" in str(e) else 400
        raise HTTPException(status_code=status, detail=str(e)) from e
    return redact_response({"reports": reports}, request)


@router.get("/{report_id}/download")
async def download_report(report_id: str, request: Request) -> FileResponse:
    svc = _service(request)
    try:
        path = svc.resolve_report(report_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ExportError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    media = {"json": "application/json", "html": "text/html", "csv": "text/csv"}.get(path.suffix.lstrip("."), "application/octet-stream")
    return FileResponse(path, media_type=media, filename=path.name)
