"""Phase 6: durable execution queue, atomic transitions, and restart recovery."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from ata.core.config.settings import Settings
from ata.core.db import db_session
from ata.core.logging.broker import LogBroker
from ata.execution import queue as queue_mod
from ata.execution.orchestrator import ExecutionOrchestrator, TERMINAL

BACKEND_DIR = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "seeded_failure_app"


def _seed_project(settings: Settings) -> None:
    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("prj_queue", "q", str(FIXTURE), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )


def test_queue_transitions_are_atomic_and_terminal(tmp_path: Path):
    settings = Settings(data_dir=tmp_path)
    _seed_project(settings)
    orch = ExecutionOrchestrator(settings, LogBroker())
    rec = orch.start(
        project_id="prj_queue",
        tests=[{"id": "ok", "kind": "project_test", "name": "ok", "command": ["/opt/ata/venv/bin/python", "-V"]}],
        timeout_s=30,
    )
    eid = rec["id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        row = orch.get(eid)
        if row and row["status"] in TERMINAL:
            break
        time.sleep(0.2)
    assert row["status"] in TERMINAL
    with db_session(settings.db_path) as conn:
        q = conn.execute("SELECT * FROM execution_queue WHERE execution_id=?", (eid,)).fetchone()
        assert q is not None
        assert q["state"] == "completed"
        assert q["attempt"] == 1
        assert q["finished_at"] is not None
        assert q["last_error"] is None
        with pytest.raises(queue_mod.TransitionError):
            queue_mod.enqueue(conn, eid, queue_mod._now())
        with pytest.raises(queue_mod.TransitionError):
            queue_mod.transition(conn, eid, "running", execution_status="running")


def test_recover_interrupted_reconciles_all_non_terminal_rows(tmp_path: Path):
    settings = Settings(data_dir=tmp_path)
    _seed_project(settings)
    now = "2026-01-01T00:00:00+00:00"
    with db_session(settings.db_path) as conn:
        for eid, state, estatus in [
            ("exe_stuck_queued", "queued", "queued"),
            ("exe_stuck_running", "running", "running"),
            ("exe_stuck_cancelling", "cancelling", "running"),
        ]:
            conn.execute(
                "INSERT INTO executions(id,project_id,status,started_at) VALUES (?,?,?,?)",
                (eid, "prj_queue", estatus, now),
            )
            conn.execute(
                "INSERT INTO execution_queue(execution_id,state,cancel_requested,attempt,enqueued_at,started_at,worker_pid)"
                " VALUES (?,?,?,?,?,?,?)",
                (eid, state, 0 if state == "queued" else 1, 1 if state != "queued" else 0, now, now, 999999),
            )
            conn.execute(
                "INSERT INTO evidence(id,execution_id,correlation_id,source,kind,ts) VALUES (?,?,?,?,?,?)",
                (f"ev_{eid}", eid, f"cor_{eid}", "system", "status", now),
            )
    leftover = settings.runs_dir / "exe_stuck_running" / "workspace"
    leftover.mkdir(parents=True)
    (leftover / "temp.txt").write_text("scratch", encoding="utf-8")

    recovered = queue_mod.recover_interrupted(settings.db_path, settings.runs_dir)
    assert set(recovered) == {"exe_stuck_queued", "exe_stuck_running", "exe_stuck_cancelling"}
    assert not leftover.exists()
    assert queue_mod.recover_interrupted(settings.db_path, settings.runs_dir) == []
    with db_session(settings.db_path) as conn:
        for eid in recovered:
            exe = conn.execute("SELECT * FROM executions WHERE id=?", (eid,)).fetchone()
            q = conn.execute("SELECT * FROM execution_queue WHERE execution_id=?", (eid,)).fetchone()
            summary = json.loads(exe["summary_json"])
            assert exe["status"] == "cancelled"
            assert exe["finished_at"] is not None
            assert summary["recovered"] is True
            assert summary["reason"] == "backend_restarted"
            assert q["state"] == "completed"
            assert q["finished_at"] is not None
            assert conn.execute("SELECT COUNT(*) AS n FROM evidence WHERE execution_id=?", (eid,)).fetchone()["n"] == 1


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_backend(data_dir: Path, port: int, token: str) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env.update(
        {
            "ATA_DATA_DIR": str(data_dir),
            "ATA_API_TOKEN": token,
            "ATA_ALLOWED_PROJECT_ROOTS": str(FIXTURE),
            "PYTHONPATH": str(BACKEND_DIR / "src"),
        }
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ata.api.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    with httpx.Client(timeout=2.0) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise AssertionError("backend exited during startup")
            try:
                if client.get(f"{base}/api/health").status_code == 200:
                    return proc
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
    raise AssertionError("backend did not become ready")


def _stop_backend(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    proc.wait(timeout=10)


def test_backend_restart_during_execution_reconciles_to_terminal(tmp_path: Path):
    port = _free_port()
    token = "restart-test-token"
    base = f"http://127.0.0.1:{port}"
    headers = {"X-ATA-Token": token}
    data_dir = tmp_path / "data"
    proc = _start_backend(data_dir, port, token)
    try:
        with httpx.Client(base_url=base, headers=headers, timeout=10.0) as client:
            project = client.post(
                "/api/projects", json={"name": "restart", "root_path": str(FIXTURE)}
            ).json()["project"]
            assert client.post(f"/api/projects/{project['id']}/analyze").status_code == 200
            started = client.post(
                "/api/executions",
                json={
                    "project_id": project["id"],
                    "timeout_s": 60,
                    "inline_tests": [
                        {
                            "id": "slow",
                            "kind": "project_test",
                            "name": "sleep",
                            "command": ["/opt/ata/venv/bin/python", "-c", "import time; time.sleep(30)"],
                        }
                    ],
                },
            )
            assert started.status_code == 200, started.text
            eid = started.json()["execution"]["id"]
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                status = client.get(f"/api/executions/{eid}").json()["execution"]["status"]
                if status == "running":
                    break
                time.sleep(0.2)
            assert status == "running"
    finally:
        _stop_backend(proc)

    proc = _start_backend(data_dir, port, token)
    try:
        with httpx.Client(base_url=base, headers=headers, timeout=10.0) as client:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                execution = client.get(f"/api/executions/{eid}").json()["execution"]
                if execution["status"] in TERMINAL:
                    break
                time.sleep(0.2)
            assert execution["status"] == "cancelled", execution
            assert execution["summary"].get("recovered") is True
            assert execution["summary"].get("reason") == "backend_restarted"
            assert execution["finished_at"] is not None
            with db_session(data_dir / "ata.db") as conn:
                q = conn.execute("SELECT state FROM execution_queue WHERE execution_id=?", (eid,)).fetchone()
                assert q["state"] == "completed"
    finally:
        _stop_backend(proc)
