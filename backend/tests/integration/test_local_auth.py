"""Phase 6: local authentication, host and origin trust boundaries."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.api.security import SESSION_COOKIE, load_or_create_local_token

pytestmark = pytest.mark.no_auth_header

TOKEN = "test-local-token"
DASHBOARD_ORIGIN = "http://127.0.0.1:3100"


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(tmp_path))
    monkeypatch.setenv("ATA_API_TOKEN", TOKEN)
    return TestClient(create_app())


def test_health_is_reachable_without_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/health").status_code == 200


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/projects"),
    ("PUT", "/api/settings"),
    ("POST", "/api/executions"),
    ("DELETE", "/api/projects/prj_missing"),
    ("GET", "/api/logs/stream"),
    ("GET", "/api/reports"),
    ("GET", "/api/settings"),
    ("GET", "/api/history"),
    ("GET", "/api/errors"),
])
def test_state_changing_and_sensitive_endpoints_require_token(method: str, path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.request(method, path).status_code == 401
        assert client.request(method, path, headers={"X-ATA-Token": "wrong"}).status_code == 401


def test_dns_rebinding_host_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        res = client.get("/api/health", headers={"Host": "evil.example"})
        assert res.status_code == 403
        res = client.post("/api/projects", headers={"X-ATA-Token": TOKEN, "Host": "evil.example"}, json={})
        assert res.status_code == 403


def test_hostile_origin_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        res = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert res.status_code == 403
        res = client.post("/api/projects", headers={"X-ATA-Token": TOKEN, "Origin": "https://evil.example"}, json={})
        assert res.status_code == 403


def test_session_cookie_allows_dashboard_requests_without_leaking_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        session = client.get("/api/auth/session", headers={"Origin": DASHBOARD_ORIGIN})
        assert session.status_code == 200
        assert session.json() == {"authenticated": True}
        assert TOKEN not in session.text
        cookie = session.cookies.get(SESSION_COOKIE)
        assert cookie == TOKEN
        set_cookie = session.headers.get("set-cookie", "")
        assert "HttpOnly" in set_cookie
        assert "samesite=strict" in set_cookie.lower()
        res = client.post("/api/projects", headers={"Origin": DASHBOARD_ORIGIN}, json={"name": "demo", "root_path": str(tmp_path)})
        assert res.status_code == 200
        res = client.get("/api/settings", headers={"Origin": DASHBOARD_ORIGIN})
        assert res.status_code == 200


def test_sse_requires_auth_and_rejects_hostile_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/logs/stream", headers={"Origin": DASHBOARD_ORIGIN}).status_code == 401
        session = client.get("/api/auth/session", headers={"Origin": DASHBOARD_ORIGIN})
        assert session.status_code == 200
        assert client.get("/api/logs/stream", headers={"Origin": "https://evil.example"}).status_code == 403
        with client.stream("GET", "/api/logs/stream", headers={"Origin": DASHBOARD_ORIGIN}) as res:
            assert res.status_code == 200
            line = next(res.iter_lines())
            assert "event: system" in line


def test_cors_preflight_for_dashboard_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    with _client(tmp_path, monkeypatch) as client:
        res = client.options(
            "/api/projects",
            headers={"Origin": DASHBOARD_ORIGIN, "Access-Control-Request-Method": "POST"},
        )
        assert res.status_code == 200
        assert res.headers.get("access-control-allow-credentials") == "true"
        res = client.options(
            "/api/projects",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert res.status_code != 200


def test_generated_local_token_is_private_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ATA_API_TOKEN", raising=False)
    token = load_or_create_local_token(tmp_path, None)
    assert len(token) >= 32
    path = tmp_path / ".local_token"
    assert path.read_text(encoding="utf-8").strip() == token
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert load_or_create_local_token(tmp_path, None) == token
