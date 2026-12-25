"""Phase 4 hardening: response-boundary redaction, path safety, allowlists, settings invariants."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.api.routes.executions import (
    _check_base_url,
    _check_command_tokens,
    _check_server,
    _validate_test,
)
from ata.core.config.settings import (
    MUTABLE_SETTINGS_FIELDS,
    SAHER_OCCUPIED_PORTS,
    Settings,
    load_settings,
    validate_settings_patch,
)
from ata.core.db.connection import db_session
from ata.core.logging.broker import LogBroker
from ata.core.retention import cleanup_execution
from ata.execution.evidence import EvidenceStore
from ata.execution.workspace import cleanup_workspace
from ata.localization.service import read_source_snippet
from ata.reporting.service import ReportService


def _seed(tmp_path: Path) -> Path:
    """Seed one execution with built-in and custom secrets across every evidence surface."""
    data = tmp_path / "data"
    runs = data / "runs"
    art = runs / "exe_h" / "artifacts"
    art.mkdir(parents=True)
    (art / "console.log").write_text("password=hunter2 custom_label=MY_CUSTOM_SECRET\n", encoding="utf-8")
    (art / "blob.bin").write_text("Bearer jwt.secret.value custom_label=MY_CUSTOM_SECRET\n", encoding="utf-8")
    (art / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (data / "logs" / "system").mkdir(parents=True)
    (data / "logs" / "system" / "system.log").write_text(
        json.dumps({"message": "api_key=topsecret custom_label=MY_CUSTOM_SECRET"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    src = tmp_path / "project"
    (src / "src").mkdir(parents=True)
    (src / "src" / "app.py").write_text("token='abc123'\ncustom_label='MY_CUSTOM_SECRET'\n", encoding="utf-8")

    db = data / "ata.db"
    with db_session(db) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("p", "P", str(src), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        summary = {
            "status": "failed",
            "tests_total": 1,
            "tests_passed": 0,
            "tests_failed": 1,
            "results": [{"test_id": "t1", "kind": "project_test", "status": "failed", "error": "token=abc123"}],
        }
        conn.execute(
            "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("exe_h", "p", "failed", "manual", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z",
             json.dumps({"api_token": "supersecret"}), json.dumps(summary)),
        )
        conn.execute(
            "INSERT INTO evidence(id,execution_id,test_id,correlation_id,source,kind,severity,message,ts,payload_json,artifact_path) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("ev1", "exe_h", "t1", "cor1", "browser", "console", "ERROR",
             "Bearer jwt.secret.value password=hunter2 custom_label=MY_CUSTOM_SECRET",
             "2026-01-01T00:00:10Z", json.dumps({"cookie": "sid=xyz", "custom_label": "MY_CUSTOM_SECRET"}),
             "artifacts/console.log"),
        )
        conn.execute(
            "INSERT INTO logs(execution_id,project_id,severity,component,message,ts,payload_json) "
            "VALUES (?,?,?,?,?,?,?)",
            ("exe_h", "p", "ERROR", "runner", "api_key=topsecret custom_label=MY_CUSTOM_SECRET",
             "2026-01-01T00:00:11Z", json.dumps({"secret": "supersecret"})),
        )
        conn.execute(
            "INSERT INTO correlations(id,execution_id,evidence_id,kind,confidence,summary,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("corr1", "exe_h", "ev1", "stack_frame", 0.9, "token=abc123 custom_label=MY_CUSTOM_SECRET",
             "2026-01-01T00:00:20Z"),
        )
        conn.execute(
            "INSERT INTO localization_runs(id,execution_id,project_id,status,summary_json,created_at) "
            "VALUES (?,?,?,?,?,?)",
            ("loc1", "exe_h", "p", "completed", json.dumps({"top": 1}), "2026-01-01T00:00:30Z"),
        )
        conn.execute(
            "INSERT INTO suspects(id,localization_run_id,execution_id,rank,score,file_path,explanation_text,confidence) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("s1", "loc1", "exe_h", 1, 0.87, "src/app.py", "custom_label=MY_CUSTOM_SECRET token=abc123", "high"),
        )
    return data


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_RETENTION_DAYS", "3650")
    monkeypatch.setenv("ATA_REDACTION_EXTRA_KEYS", "custom_label")
    return TestClient(create_app())


SECRETS = ("hunter2", "abc123", "topsecret", "supersecret", "jwt.secret.value", "sid=xyz", "MY_CUSTOM_SECRET")


def test_redaction_audit_covers_all_api_read_and_export_surfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        responses = [
            client.get("/api/executions"),
            client.get("/api/executions/exe_h"),
            client.get("/api/executions/exe_h/evidence"),
            client.get("/api/executions/exe_h/errors?include_correlation=true"),
            client.get("/api/executions/exe_h/localization"),
            client.post("/api/executions/exe_h/localization"),
            client.get("/api/executions/exe_h/correlations"),
            client.get("/api/errors?include_correlation=true"),
            client.get("/api/history"),
            client.get("/api/history/exe_h"),
            client.get("/api/history/regression?target_id=exe_h"),
            client.get("/api/settings"),
            client.get("/api/executions/exe_h/artifacts/console.log"),
            client.get("/api/executions/exe_h/artifacts/blob.bin"),
        ]
        created = client.post("/api/reports", json={"execution_id": "exe_h"})
        assert created.status_code == 200, created.text
        for report in created.json()["reports"]:
            responses.append(client.get(report["download_url"]))
            responses.append(client.get("/api/reports"))

        for r in responses:
            assert r.status_code == 200, (r.url, r.text)
            for secret in SECRETS:
                assert secret not in r.text, (r.url, secret, r.text[:400])

        # Built-in extra keys are appended to log stream too.
        broker = LogBroker(extra_redaction_keys=("custom_label",))

        async def _publish():
            await broker.publish({"message": "custom_label=MY_CUSTOM_SECRET password=hunter2"})

        import asyncio

        q = asyncio.run(_subscribe_and_publish(broker, _publish))
        text = json.dumps(q.get_nowait())
        for secret in ("MY_CUSTOM_SECRET", "hunter2"):
            assert secret not in text


async def _subscribe_and_publish(broker: LogBroker, publish):
    q = await broker.subscribe()
    await publish()
    return q


def test_artifact_and_report_path_traversal_and_symlinks_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(tmp_path)
    data = tmp_path / "data"
    runs = data / "runs"
    outside = tmp_path / "outside.txt"
    outside.write_text("password=hunter2 custom_label=MY_CUSTOM_SECRET", encoding="utf-8")
    (runs / "exe_h" / "artifacts" / "escape.txt").symlink_to(outside)

    store = EvidenceStore(data / "ata.db", runs)
    for bad in ("../../outside.txt", "/etc/passwd", "../outside.txt", "artifacts/../outside.txt", "escape.txt"):
        assert store.resolve_artifact("exe_h", bad) is None, bad
    assert store.resolve_artifact("exe_h", "artifacts/console.log") is not None

    svc = ReportService(data / "ata.db", runs)
    for bad in ("../ata.db", "../../outside.txt", "rpt_../../ata.db", "exe_h/../ata.db"):
        with pytest.raises((LookupError, Exception)):
            svc.resolve_report(bad)

    with _client(tmp_path, monkeypatch) as client:
        for bad in ("../../outside.txt", "escape.txt", "../../../etc/passwd"):
            r = client.get(f"/api/executions/exe_h/artifacts/{bad}")
            assert r.status_code in (400, 404), (bad, r.text)
        r = client.get("/api/reports/..%2F..%2Fata.db/download")
        assert r.status_code in (400, 404)


def test_filesystem_boundaries_for_retention_and_source_snippets(tmp_path: Path) -> None:
    data = tmp_path / "data"
    runs = data / "runs"
    runs.mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("important", encoding="utf-8")
    (victim / "child").mkdir()
    settings = Settings(data_dir=data)

    with pytest.raises((ValueError, OSError)):
        cleanup_execution(settings, "../victim")
    with pytest.raises((ValueError, OSError)):
        cleanup_workspace(victim, runs)
    (runs / "link").symlink_to(victim)
    with pytest.raises((ValueError, OSError)):
        cleanup_workspace(runs / "link", runs)
    assert marker.read_text(encoding="utf-8") == "important"

    snippet = read_source_snippet(tmp_path, "../../etc/passwd", 1, 2)
    assert "root:" not in json.dumps(snippet)
    snippet2 = read_source_snippet(tmp_path, "src/app.py", 1, 2)
    assert "abc123" not in json.dumps(snippet2)


def test_command_process_and_url_allowlists() -> None:
    blocked = set(SAHER_OCCUPIED_PORTS)
    for bad in (
        ["/bin/sh", "-c", "id"],
        ["/opt/ata/venv/bin/python/../../bin/sh"],
        ["../escape"],
        ["~/bin/tool"],
        [],
        [""],
    ):
        with pytest.raises(HTTPException) as exc:
            _check_command_tokens(bad, "cmd")
        assert exc.value.status_code == 400
    _check_command_tokens(["/opt/ata/venv/bin/python", "-V"], "cmd")

    for bad_port in sorted(blocked):
        with pytest.raises(HTTPException) as exc:
            _check_server({"command": ["/opt/ata/venv/bin/python", "-V"], "port": bad_port}, blocked)
        assert exc.value.status_code == 400
    with pytest.raises(HTTPException):
        _check_base_url("http://127.0.0.1:3000/", blocked)
    for bad in (
        "http://example.com/",
        "https://127.0.0.1:18080/",
        "http://user:pass@127.0.0.1:18080/",
        "http://127.0.0.1:18080/?token=abc",
        "http://127.0.0.1/",
    ):
        with pytest.raises(HTTPException) as exc:
            _check_base_url(bad, blocked)
        assert exc.value.status_code == 400
    assert _check_base_url("http://127.0.0.1:18080/", blocked) == ("http://127.0.0.1:18080", 18080)

    for bad_test in (
        {"kind": "unknown"},
        {"kind": "browser_flow", "target": {"url": "http://example.com/"}},
        {"kind": "api_probe", "base_port": 3000, "target": {"path": "/ok"}},
        {"kind": "api_probe", "base_port": 18080, "target": {"path": "/../etc/passwd"}},
        {"kind": "project_test", "command": ["/bin/sh"], "server": {"command": ["../x"], "port": 18080}},
    ):
        with pytest.raises(HTTPException) as exc:
            _validate_test(bad_test, blocked)
        assert exc.value.status_code == 400


def test_settings_validation_cannot_weaken_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_RETENTION_DAYS", "3650")
    base = Settings()
    for bad in (
        {"blocked_ports": []},
        {"api_host": "0.0.0.0"},
        {"allow_external_bind": True},
        {"retention_enabled": False},
        {"redaction_enabled": False},
        {"api_port": 3000},
        {"max_export_bytes": 10},
        {"max_concurrent_executions": 999},
        {"unknown_field": 1},
    ):
        with pytest.raises((ValueError, TypeError)):
            validate_settings_patch(base, bad)

    with _client(tmp_path, monkeypatch) as client:
        for bad in (
            {"blocked_ports": []},
            {"api_port": 4000},
            {"retention_enabled": False},
            {"allow_external_bind": True},
            {"max_inline_tests": 0},
            {"data_dir": "/tmp"},
        ):
            r = client.put("/api/settings", json=bad)
            assert r.status_code == 400, (bad, r.text)
        ok = client.put("/api/settings", json={"retention_days": 60, "max_concurrent_executions": 3, "redaction_extra_keys": ["custom_label"]})
        assert ok.status_code == 200, ok.text
        settings_file = tmp_path / "data" / "settings.json"
        raw = json.loads(settings_file.read_text(encoding="utf-8"))
        assert set(raw) <= set(MUTABLE_SETTINGS_FIELDS)
        assert "data_dir" not in raw and "blocked_ports" not in raw
        monkeypatch.delenv("ATA_RETENTION_DAYS")
        assert load_settings(tmp_path / "data").retention_days == 60
        assert load_settings(tmp_path / "data").max_concurrent_executions == 3
        assert load_settings(tmp_path / "data").blocked_ports >= SAHER_OCCUPIED_PORTS


def test_loopback_and_saher_defaults_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    s = Settings()
    assert s.api_host in {"127.0.0.1", "localhost", "::1"}
    assert SAHER_OCCUPIED_PORTS <= set(s.blocked_ports)
    with pytest.raises(ValueError):
        Settings(api_port=3000)
    with pytest.raises(ValueError):
        Settings(dashboard_port=4000)
    with pytest.raises(ValueError):
        Settings(api_host="0.0.0.0")
    s.validate_ports()
