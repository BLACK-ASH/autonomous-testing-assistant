from __future__ import annotations

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.logger import reset_logging

FIXTURE = str((__import__("pathlib").Path(__file__).resolve().parents[1] / "fixtures" / "mern_app").resolve())


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_API_PORT", "18110")
    monkeypatch.setenv("ATA_DASHBOARD_PORT", "13110")
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str((__import__("pathlib").Path(__file__).resolve().parents[1] / "fixtures").resolve()))
    reset_logging()
    return TestClient(create_app())


def test_connect_list_analyze_and_get_latest(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.post("/api/projects", json={"name": "fixture", "root_path": FIXTURE})
        assert r.status_code == 200
        project = r.json()["project"]
        pid = project["id"]
        assert project["adapter_id"] == "mern"

        r = client.get("/api/projects")
        assert r.status_code == 200
        assert any(p["id"] == pid for p in r.json()["items"])

        r = client.post(f"/api/projects/{pid}/analyze")
        assert r.status_code == 200
        body = r.json()
        summary = body["analysis"]["summary"]
        assert summary["file_count"] >= 4
        assert summary["api_endpoint_count"] >= 3
        assert summary["test_case_count"] >= 1
        # env names only
        assert body["analysis"]["profile"]["env_key_names"] == ["MONGO_URL", "JWT_SECRET", "PORT"]

        r = client.get(f"/api/projects/{pid}/analysis/latest")
        assert r.status_code == 200
        latest = r.json()["analysis"]
        paths = {f["rel_path"] for f in latest["source_files"]}
        assert "src/routes/users.js" in paths
        surfaces = {(s["kind"], s["method"], s["path"]) for s in latest["surfaces"]}
        assert ("api_endpoint", "GET", "/health") in surfaces


def test_recommendations_endpoint_returns_rationale(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.post("/api/projects", json={"name": "fixture", "root_path": FIXTURE})
        pid = r.json()["project"]["id"]
        client.post(f"/api/projects/{pid}/analyze")
        recs = client.get(f"/api/projects/{pid}/recommendations")
        assert recs.status_code == 200
        items = recs.json()["items"]
        assert any(i["kind"] == "api_probe" for i in items)
        assert any(i["kind"] == "browser_flow" for i in items)
        assert any(i["kind"] == "project_test" for i in items)
        assert all(i["rationale"] for i in items)


def test_rejects_path_outside_allowed_roots(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.post("/api/projects", json={"name": "bad", "root_path": "/tmp"})
        assert r.status_code == 400
        assert "outside allowed roots" in r.json()["detail"].lower()
