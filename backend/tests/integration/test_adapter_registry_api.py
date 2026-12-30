from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.logger import reset_logging

FIXTURE = str((Path(__file__).resolve().parents[1] / "fixtures" / "mern_app").resolve())


def _client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_API_PORT", "18120")
    monkeypatch.setenv("ATA_DASHBOARD_PORT", "13120")
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str((Path(__file__).resolve().parents[1] / "fixtures").resolve()) + "," + str(tmp_path))
    reset_logging()
    return TestClient(create_app())


def test_registry_lists_mern_and_python_adapters(tmp_path: Path, monkeypatch) -> None:
    with _client(tmp_path, monkeypatch) as client:
        r = client.get("/api/projects/adapters")
        assert r.status_code == 200
        ids = {x["adapter_id"] for x in r.json()["items"]}
        assert {"mern", "python"}.issubset(ids)
        mern = next(x for x in r.json()["items"] if x["adapter_id"] == "mern")
        assert mern["contract_version"] == "1.0.0"
        assert "run_command" in mern["capabilities"]
        assert mern["start_command"] == ["npm", "run", "start"]
        assert mern["signal_sources"] == ["stdout", "stderr"]
        assert "--coverage" in mern["coverage_hook"]


def test_python_project_detected_with_capability_report_only(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "pyproj"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname="demo"\ndependencies=["fastapi"]\n', encoding="utf-8")
    with _client(tmp_path, monkeypatch) as client:
        created = client.post("/api/projects", json={"name": "pyproj", "root_path": str(root)})
        assert created.status_code == 200, created.text
        project = created.json()["project"]
        assert project["adapter_id"] == "python"
        assert project["supported"] is True
        assert project["capabilities"] == ["detect", "profile"]

        analyzed = client.post(f"/api/projects/{project['id']}/analyze")
        assert analyzed.status_code == 200, analyzed.text
        analysis = analyzed.json()["analysis"]
        assert analysis["supported"] is True
        assert analysis["capabilities"] == ["detect", "profile"]
        assert analysis["summary"]["test_case_count"] == 0


def test_unsupported_project_returns_none_capabilities(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    (root / "notes.txt").write_text("hello", encoding="utf-8")
    with _client(tmp_path, monkeypatch) as client:
        created = client.post("/api/projects", json={"name": "plain", "root_path": str(root)})
        assert created.status_code == 200, created.text
        project = created.json()["project"]
        assert project["adapter_id"] == "none"
        assert project["supported"] is False
        assert project["capabilities"] == []
        assert project["status"] == "unsupported"
        assert "No supported adapter" in (project["unsupported_reason"] or "")

        analyzed = client.post(f"/api/projects/{project['id']}/analyze")
        assert analyzed.status_code == 200, analyzed.text
        payload = analyzed.json()["analysis"]
        assert payload["supported"] is False
        assert payload["capabilities"] == []
        assert payload["summary"]["capabilities"] == []


def test_mern_still_detected_through_registry(tmp_path: Path, monkeypatch) -> None:
    with _client(tmp_path, monkeypatch) as client:
        created = client.post("/api/projects", json={"name": "fixture", "root_path": FIXTURE})
        assert created.status_code == 200
        project = created.json()["project"]
        assert project["adapter_id"] == "mern"
        assert "discover_surfaces" in project["capabilities"]
