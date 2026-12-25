from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ata.execution.supervisor import run_job


def test_supervisor_runs_project_test_and_writes_evidence(tmp_path: Path, monkeypatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "ok.txt").write_text("ok", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    events = artifacts / "events.jsonl"
    result = artifacts / "result.json"
    monkeypatch.setenv("ATA_EVENTS_PATH", str(events))
    monkeypatch.setenv("ATA_RESULT_PATH", str(result))
    monkeypatch.setenv("ATA_ARTIFACTS", str(artifacts))
    monkeypatch.setenv("ATA_WORKSPACE", str(work))
    job = {
        "execution_id": "exe_test",
        "tests": [
            {
                "id": "t1",
                "test_id": "t1",
                "kind": "project_test",
                "name": "ok",
                "command": [sys.executable, "-c", "print('hello')"],
                "timeout_s": 10,
            }
        ],
    }
    summary = run_job(job)
    assert summary["status"] == "passed"
    assert result.exists()
    lines = [json.loads(l) for l in events.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert any(e.get("kind") == "status" and e.get("message") == "execution started" for e in lines)
    assert any(e.get("source") == "project_test" and "hello" in e.get("message", "") for e in lines)


def test_supervisor_api_probe_records_redacted_exchange(tmp_path: Path, monkeypatch) -> None:
    # local server
    srv = subprocess.Popen([sys.executable, "-c", "from http.server import HTTPServer, BaseHTTPRequestHandler;\nclass H(BaseHTTPRequestHandler):\n def do_GET(self):\n  b=b'{\"ok\":true}'; self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(b)\n def log_message(self,*a): pass\nHTTPServer(('127.0.0.1',18081),H).serve_forever()"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import socket
        import time
        deadline=time.time()+3
        while time.time()<deadline:
            try:
                with socket.create_connection(("127.0.0.1",18081),timeout=0.2): break
            except OSError: time.sleep(0.05)
        artifacts = tmp_path / "artifacts"; artifacts.mkdir()
        monkeypatch.setenv("ATA_EVENTS_PATH", str(artifacts/"events.jsonl"))
        monkeypatch.setenv("ATA_RESULT_PATH", str(artifacts/"result.json"))
        monkeypatch.setenv("ATA_ARTIFACTS", str(artifacts))
        monkeypatch.setenv("ATA_WORKSPACE", str(tmp_path))
        summary = run_job({"execution_id":"exe_api","tests":[{"id":"a1","test_id":"a1","kind":"api_probe","name":"health","target":{"method":"GET","path":"/?token=secret"},"base_port":18081,"timeout_s":5}]})
        assert summary["status"] == "passed"
        events = [json.loads(l) for l in (artifacts/"events.jsonl").read_text().splitlines() if l.strip()]
        http = [e for e in events if e.get("kind")=="http_exchange"]
        assert http
        payload = http[0].get("payload", {})
        assert payload.get("status_code") == 200
        assert "secret" not in json.dumps(payload)
    finally:
        srv.terminate(); srv.wait(timeout=3)
