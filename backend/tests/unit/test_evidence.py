"""Phase 2 evidence normalization, stack parsing, and persistence tests."""

from __future__ import annotations

import json
from pathlib import Path

from ata.core.db import db_session
from ata.execution.evidence import EvidenceStore, normalize_evidence
from ata.execution.stacktrace import parse_stack_trace


def test_parse_stack_trace_handles_chrome_and_python_frames() -> None:
    text = (
        "TypeError: Cannot read properties of undefined (reading 'name')\n"
        "    at getUser (/workspace/server/routes/users.js:42:15)\n"
        "    at async /workspace/server/app.js:18:5\n"
        '  File "/workspace/server/handler.py", line 77, in handle\n'
        "    return user['name']\n"
    )
    frames = parse_stack_trace(text)
    assert frames[0]["file"].endswith("server/routes/users.js")
    assert frames[0]["line"] == 42
    assert frames[0]["column"] == 15
    assert frames[0]["function"] == "getUser"
    assert frames[1]["line"] == 18
    assert any(f["file"].endswith("server/handler.py") and f["line"] == 77 for f in frames)


def test_normalize_evidence_redacts_secrets_and_builds_correlation() -> None:
    event = {
        "source": "api",
        "kind": "http_exchange",
        "severity": "ERROR",
        "message": "GET /api/users?token=supersecret123 failed with Bearer abc.def.ghi",
        "payload": {"authorization": "Bearer abc.def.ghi", "status": 500, "api_key": "k-123"},
        "stack_trace": "Error: failed password=hunter2 at /app/server.js:10:3",
    }
    rec = normalize_evidence(event, execution_id="exe_1", test_id="tst_1")
    assert rec["execution_id"] == "exe_1"
    assert rec["test_id"] == "tst_1"
    assert rec["correlation_id"] == "exe_1:tst_1"
    assert rec["id"].startswith("evd_")
    assert rec["ts"]
    assert "supersecret123" not in json.dumps(rec)
    assert "hunter2" not in json.dumps(rec)
    assert "abc.def.ghi" not in json.dumps(rec)
    assert "k-123" not in json.dumps(rec)
    assert rec["payload"]["status"] == 500


def test_evidence_store_persists_and_filters_without_leaking_secrets(tmp_path: Path) -> None:
    db_path = tmp_path / "ata.db"
    store = EvidenceStore(db_path, tmp_path / "runs")
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("prj_1", "p", str(tmp_path), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO executions(id,project_id,status,started_at) VALUES (?,?,?,?)",
            ("exe_1", "prj_1", "running", "2026-01-01T00:00:00+00:00"),
        )
    rec = store.add(
        {
            "execution_id": "exe_1",
            "test_id": "tst_1",
            "source": "browser",
            "kind": "console_error",
            "severity": "ERROR",
            "message": "failed with api_key=leaked_value_999",
            "payload": {"url": "http://127.0.0.1:8080/login?token=s3cr3t"},
        }
    )
    items = store.list_for_execution("exe_1")
    assert len(items) == 1
    assert items[0]["id"] == rec["id"]
    assert "leaked_value_999" not in json.dumps(items)
    assert "s3cr3t" not in json.dumps(items)
    assert len(store.list_errors()) == 1


def test_redacts_json_quoted_secret_values() -> None:
    event = {
        "source": "api",
        "kind": "http_exchange",
        "severity": "ERROR",
        "message": 'response {"token":"supersecret123","status":500}',
        "payload": {"response_preview": '{"token":"supersecret123"}', "error": 'token\\":\\"supersecret123\\"'},
    }
    rec = normalize_evidence(event, execution_id="exe_1")
    assert "supersecret123" not in json.dumps(rec)
    assert '"status":500' in rec["message"] or "status" in rec["message"]


def test_redacts_har_name_value_pairs() -> None:
    har = {
        "log": {
            "entries": [
                {
                    "request": {
                        "url": "http://127.0.0.1:18080/api?api_key=query_secret_xyz",
                        "headers": [{"name": "X-Api-Key", "value": "header_secret_xyz"}],
                        "queryString": [{"name": "api_key", "value": "param_secret_xyz"}],
                    }
                }
            ]
        }
    }
    rec = normalize_evidence({"source": "browser", "kind": "artifact", "message": "har", "payload": har}, execution_id="exe_1")
    dumped = json.dumps(rec)
    assert "query_secret_xyz" not in dumped
    assert "header_secret_xyz" not in dumped
    assert "param_secret_xyz" not in dumped
    assert rec["payload"]["log"]["entries"][0]["request"]["queryString"][0]["value"] == "[REDACTED]"


def test_artifact_paths_are_confined_and_text_redacted(tmp_path: Path) -> None:
    store = EvidenceStore(tmp_path / "ata.db", tmp_path / "runs")
    rel = store.save_artifact("exe_1", "logs/backend.txt", "password=supersecret\nok\n")
    assert rel == "artifacts/logs/backend.txt"
    content = store.resolve_artifact("exe_1", rel).read_text()
    assert "supersecret" not in content
    assert "ok" in content
    assert store.resolve_artifact("exe_1", "../../etc/passwd") is None
    assert store.resolve_artifact("exe_1", "artifacts/../../outside") is None
