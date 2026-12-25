"""Execution API validation, cancellation, timeout, and isolation boundary tests."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.config.settings import Settings
from ata.execution.isolation import IsolationBlocked, verify_isolation

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "seeded_failure_app"
SLEEP_CMD = ["/opt/ata/venv/bin/python", "-c", "import time; time.sleep(30)"]


try:
    verify_isolation(Settings())
    ISOLATION_OK = True
except IsolationBlocked:
    ISOLATION_OK = False


def _client(tmp_path: Path) -> TestClient:
    import os

    os.environ["ATA_DATA_DIR"] = str(tmp_path / "data")
    return TestClient(create_app())


def _wait_terminal(client: TestClient, eid: str, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    execution: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/executions/{eid}")
        assert r.status_code == 200
        execution = r.json()["execution"]
        if execution["status"] in {"passed", "failed", "cancelled", "blocked", "timeout"}:
            return execution
        time.sleep(0.3)
    raise AssertionError(f"execution {eid} did not finish: {execution}")


def test_api_rejects_unsafe_execution_requests(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "api-validation"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        pid = project["id"]

        cases = [
            {"project_id": pid, "inline_tests": [{"id": "bad_cmd", "kind": "project_test", "command": ["/bin/sh", "-c", "id"]}]},
            {"project_id": pid, "inline_tests": [{"id": "bad_url", "kind": "browser_flow", "target": {"url": "http://example.com/"}}]},
            {"project_id": pid, "inline_tests": [{"id": "bad_path", "kind": "api_probe", "base_port": 18080, "target": {"path": "/../../etc/passwd"}}]},
            {"project_id": pid, "inline_tests": [{"id": "bad_srv", "kind": "project_test", "command": ["/opt/ata/venv/bin/python", "-V"], "server": {"command": ["../escape"], "port": 18080}}]},
        ]
        for body in cases:
            r = client.post("/api/executions", json=body)
            assert r.status_code == 400, (body, r.text)

        assert client.post("/api/executions", json={"project_id": "prj_missing"}).status_code == 404
        assert client.get("/api/executions/exe_missing").status_code == 404
        assert client.post("/api/executions/exe_missing/cancel").status_code == 404


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_execution_timeout_kills_sandbox(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "timeout"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        r = client.post(
            "/api/executions",
            json={
                "project_id": project["id"],
                "timeout_s": 7,
                "inline_tests": [{"id": "slow", "kind": "project_test", "name": "sleep", "command": SLEEP_CMD, "timeout_s": 60}],
            },
        )
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        execution = _wait_terminal(client, eid, timeout=40)
        assert execution["status"] == "timeout", execution
        assert execution["summary"]["original_project_unchanged"] is True
        ev = client.get(f"/api/executions/{eid}/evidence").json()["items"]
        assert any(e["source"] == "system" and e["kind"] == "status" for e in ev)


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_execution_cancellation_stops_running_sandbox(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "cancel"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        r = client.post(
            "/api/executions",
            json={
                "project_id": project["id"],
                "timeout_s": 60,
                "inline_tests": [{"id": "hang", "kind": "project_test", "name": "sleep", "command": SLEEP_CMD, "timeout_s": 60}],
            },
        )
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if client.get(f"/api/executions/{eid}").json()["execution"]["status"] == "running":
                break
            time.sleep(0.2)
        cancel = client.post(f"/api/executions/{eid}/cancel")
        assert cancel.status_code == 200
        execution = _wait_terminal(client, eid, timeout=30)
        assert execution["status"] == "cancelled", execution
        assert execution["summary"]["original_project_unchanged"] is True


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_sandbox_blocks_writes_outside_workspace(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "fs-boundary"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        cmd = [
            "/opt/ata/venv/bin/python",
            "-c",
            "import sys; open('/opt/ata/src/PWNED', 'w').write('x')",
        ]
        r = client.post(
            "/api/executions",
            json={
                "project_id": project["id"],
                "timeout_s": 20,
                "inline_tests": [{"id": "escape", "kind": "project_test", "name": "escape", "command": cmd, "timeout_s": 20}],
            },
        )
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        execution = _wait_terminal(client, eid, timeout=30)
        assert execution["status"] == "failed", execution
        ev = client.get(f"/api/executions/{eid}/evidence").json()["items"]
        assert any(e["source"] == "project_test" and "Read-only file system" in e["message"] for e in ev)
        assert not (Path(__file__).resolve().parents[2] / "src" / "PWNED").exists()


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_sandbox_does_not_inherit_host_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATA_SYNTHETIC_SECRET_CANARY", "LEAKME123")
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "env-hygiene"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        cmd = ["/opt/ata/venv/bin/python", "-c", "import os; print('CANARY=' + os.environ.get('ATA_SYNTHETIC_SECRET_CANARY','MISSING'))"]
        r = client.post(
            "/api/executions",
            json={
                "project_id": project["id"],
                "inline_tests": [{"id": "env", "kind": "project_test", "command": cmd}],
            },
        )
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        execution = _wait_terminal(client, eid)
        assert execution["status"] == "passed", execution
        ev = client.get(f"/api/executions/{eid}/evidence").json()["items"]
        assert any("CANARY=MISSING" in e["message"] for e in ev)
        assert not any("LEAKME123" in str(e) for e in ev)


@pytest.mark.skipif(not ISOLATION_OK, reason="bwrap isolation unavailable")
def test_recommended_tests_launch_with_executable_targets(tmp_path: Path) -> None:
    mern = Path(__file__).resolve().parents[1] / "fixtures" / "mern_app"
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(mern), "name": "rec-launch"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        recs = client.get(f"/api/projects/{project['id']}/recommendations").json()["items"]
        assert any(r["kind"] == "browser_flow" for r in recs)
        assert any(r["kind"] == "api_probe" for r in recs)
        assert any(r["kind"] == "project_test" for r in recs)
        test_ids = [r["test_id"] for r in recs[:4]]
        test_ids.append(next(r["test_id"] for r in recs if r["kind"] == "project_test"))
        r = client.post("/api/executions", json={"project_id": project["id"], "test_ids": test_ids, "timeout_s": 20})
        assert r.status_code == 200, r.text
        eid = r.json()["execution"]["id"]
        execution = _wait_terminal(client, eid, timeout=40)
        assert execution["status"] in {"passed", "failed"}, execution
        job = (tmp_path / "data" / "runs" / eid / "job.json").read_text()
        assert "http://127.0.0.1:18080" in job
        assert '"base_port":18080' in job or '"base_port": 18080' in job
        assert '"command":["jest"]' in job or '"command": ["jest"]' in job
        assert str(mern) not in job
        assert not any(r.get("status") == "blocked" for r in execution["summary"].get("results", []))


def test_api_rejects_traversal_test_ids_and_saher_ports(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "ids"}).json()["project"]
        assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
        r = client.post(
            "/api/executions",
            json={"project_id": project["id"], "inline_tests": [{"id": "..", "kind": "project_test", "command": ["/opt/ata/venv/bin/python", "-V"]}]},
        )
        assert r.status_code in {400, 422}
        r = client.post(
            "/api/executions",
            json={"project_id": project["id"], "inline_tests": [{"id": "port", "kind": "api_probe", "base_port": 3000, "target": {"path": "/"}}]},
        )
        assert r.status_code == 400
