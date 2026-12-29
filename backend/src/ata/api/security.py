"""Local-only authentication, host and origin trust boundaries."""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

SESSION_COOKIE = "ata_session"
TOKEN_HEADER = "x-ata-token"
TOKEN_FILENAME = ".local_token"
ALLOWED_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})
PUBLIC_PATHS = frozenset({"/api/health", "/api/auth/session"})


def load_or_create_local_token(data_dir: Path, env_token: str | None) -> str:
    """Use ATA_API_TOKEN if set, otherwise a persistent 0600 token in data_dir."""
    if env_token and env_token.strip():
        return env_token.strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / TOKEN_FILENAME
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, token.encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return token


def allowed_origins(api_port: int, dashboard_port: int) -> frozenset[str]:
    return frozenset(
        f"{scheme}://{host}:{port}"
        for scheme in ("http", "https")
        for host in ("127.0.0.1", "localhost", "[::1]")
        for port in (api_port, dashboard_port)
    )


def _hostname(host: str | None) -> str | None:
    if not host:
        return None
    try:
        return urlsplit(f"//{host}").hostname
    except ValueError:
        return None


def _request_token(headers: Headers) -> str | None:
    header_token = headers.get(TOKEN_HEADER)
    if header_token:
        return header_token
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    cookie_header = headers.get("cookie") or ""
    for part in cookie_header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == SESSION_COOKIE:
            return value
    return None


class LocalOriginAuthMiddleware:
    """Reject non-loopback hosts/origins and unauthenticated API requests.

    `testserver` is allowed only so FastAPI's in-process TestClient can run;
    it cannot be reached over the network.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hostname = _hostname(headers.get("host"))
        if hostname not in ALLOWED_HOSTNAMES:
            await JSONResponse({"detail": "host not allowed"}, status_code=403)(scope, receive, send)
            return
        app_state = getattr(scope.get("app"), "state", None)
        settings = getattr(app_state, "settings", None)
        api_port = int(getattr(settings, "api_port", 8100))
        dashboard_port = int(getattr(settings, "dashboard_port", 3100))
        origin = headers.get("origin")
        if origin is not None and origin not in allowed_origins(api_port, dashboard_port):
            await JSONResponse({"detail": "origin not allowed"}, status_code=403)(scope, receive, send)
            return
        path: str = scope.get("path", "")
        if path not in PUBLIC_PATHS and scope.get("method") != "OPTIONS":
            token = getattr(app_state, "local_token", None)
            provided = _request_token(headers)
            if not token or not provided or not hmac.compare_digest(provided, token):
                await JSONResponse({"detail": "authentication required"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)
