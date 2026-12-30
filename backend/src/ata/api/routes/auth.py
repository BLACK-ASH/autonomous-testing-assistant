"""Local session bootstrap for the dashboard."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ata.api.security import SESSION_COOKIE

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/session")
def auth_session(request: Request) -> JSONResponse:
    response = JSONResponse({"authenticated": True})
    response.set_cookie(
        SESSION_COOKIE,
        getattr(request.app.state, "local_token", ""),
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response
