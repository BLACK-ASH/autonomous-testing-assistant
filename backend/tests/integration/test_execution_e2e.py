"""End-to-end seeded-failure test inside the verified bwrap sandbox."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.config import Settings
from ata.execution.isolation import IsolationBlocked, verify_isolation

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "seeded_failure_app"
PORT = 18091


@pytest.fixture(scope="module")
def isolation_ok(tmp_path_factory: pytest.TempPathFactory) -> bool:
    settings = Settings(data_dir=tmp_path_factory.mktemp("ata-e2e-data"))
    try:
        verify_isolation(settings)
    except IsolationBlocked:
        pytest.skip("verified isolation unavailable; refusing to run untrusted execution")
    return True


def test_seeded_failure_correlates_browser_api_backend_evidence(isolation_ok: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert isolation_ok
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    app = create_app()
    with TestClient(app) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "seeded-failure"}).json()["project"]
        aid = client.post(f"/api/projects/{project['id']}/analyze").status_code
        assert aid == 200
        assert client.get(f"/api/projects/{project['id']}/recommendations").status_code == 200

        server = {"command": ["/opt/ata/venv/bin/python", "-m", "fixture_app"], "port": PORT, "ready_timeout_s": 10}
        body = {
            "project_id": project["id"],
            "timeout_s": 90,
            "inline_tests": [
                {"id": "browser_seed", "kind": "browser_flow", "name": "Seeded browser", "target": {"path": "/", "url": f"http://127.0.0.1:{PORT}/"}, "server": server, "wait_ms": 400},
                {"id": "api_seed", "kind": "api_probe", "name": "Seeded API", "target": {"method": "GET", "path": "/api/failure"}, "base_port": PORT, "server": server},
                {"id": "project_seed", "kind": "project_test", "name": "Seeded project test", "command": ["/opt/ata/venv/bin/python", "-m", "unittest", "discover", "-s", "nonexistent"]},
            ],
        }
        r = client.post("/api/executions", json=body)
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        deadline = time.time() + 100
        execution = None
        while time.time() < deadline:
            execution = client.get(f"/api/executions/{eid}").json()["execution"]
            if execution["status"] in {"passed", "failed", "cancelled", "blocked", "timeout"}:
                break
            time.sleep(0.5)
        assert execution is not None
        assert execution["status"] == "failed", execution
        assert execution["summary"]["original_project_unchanged"] is True

        ev = client.get(f"/api/executions/{eid}/evidence").json()["items"]
        sources = {e["source"] for e in ev}
        assert {"browser", "api", "backend"} <= sources, (sources, ev[:5])
        errors = client.get("/api/errors").json()["items"]
        assert errors
        assert all(e.get("correlation_id", "").startswith(eid) for e in errors)
        assert any(e["source"] == "browser" and e["kind"] == "page_error" for e in ev)
        assert any(e["source"] == "api" and e["kind"] == "http_exchange" and e["severity"] == "ERROR" for e in ev)
        assert any(e["source"] == "backend" and "seeded backend failure" in e["message"] for e in ev)
        evidence_text = client.get(f"/api/executions/{eid}/evidence").text
        assert "supersecret123" not in evidence_text
        assert "[REDACTED]" in evidence_text
        run_dir = tmp_path / "data" / "runs" / eid
        assert not (run_dir / "workspace").exists(), "temporary workspace copy should be cleaned up"
        assert (run_dir / "artifacts" / "events.jsonl").is_file()

        har_ev = next(e for e in ev if e["kind"] == "artifact" and (e.get("payload") or {}).get("artifact_key") == "harPath")
        artifact = client.get(f"/api/executions/{eid}/artifacts/{har_ev['artifact_path']}")
        assert artifact.status_code == 200, artifact.text
        assert "supersecret123" not in artifact.text
        assert client.get(f"/api/executions/{eid}/artifacts/artifacts/../../outside").status_code in {400, 404}
