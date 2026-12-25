from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.config import Settings
from ata.execution.isolation import IsolationBlocked, verify_isolation

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "seeded_failure_app"


try:
    verify_isolation(Settings())
    ISOLATION_OK = True
except IsolationBlocked:
    ISOLATION_OK = False


def _client(tmp_path: Path) -> TestClient:
    import os
    os.environ["ATA_DATA_DIR"] = str(tmp_path / "data")
    return TestClient(create_app())


def _wait(client: TestClient, eid: str, timeout: float = 90) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ex = client.get(f"/api/executions/{eid}").json()["execution"]
        if ex["status"] in {"passed", "failed", "cancelled", "blocked", "timeout"}:
            return ex
        time.sleep(0.3)
    raise AssertionError("timeout waiting for execution")


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_execution_produces_localization_and_correlation(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "loc"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        r = client.post("/api/executions", json={
            "project_id": project["id"],
            "timeout_s": 90,
            "inline_tests": [
                {"id": "api_seed", "kind": "api_probe", "name": "seeded api", "target": {"method": "GET", "path": "/api/failure"}, "base_port": 18093, "server": {"command": ["/opt/ata/venv/bin/python", "-m", "fixture_app"], "port": 18093, "ready_timeout_s": 10}},
            ],
        })
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        ex = _wait(client, eid)
        assert ex["status"] == "failed"

        loc = client.get(f"/api/executions/{eid}/localization")
        assert loc.status_code == 200, loc.text
        data = loc.json()["localization"]
        assert data["run"]["status"] in {"ok", "no_source_index"}
        # seeded_failure_app has no indexed source files in analysis (python fixture), so unresolved/no_source_index is acceptable
        # but correlations endpoint must exist and be deterministic
        cor = client.get(f"/api/executions/{eid}/correlations")
        assert cor.status_code == 200
        assert "items" in cor.json()


def test_localization_endpoint_404_for_missing_execution(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        r = client.get("/api/executions/exe_missing/localization")
        assert r.status_code == 404
