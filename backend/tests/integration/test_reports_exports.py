"""Phase 4: reproducible redacted JSON/HTML/CSV evidence bundles + reports API."""

from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.db.connection import db_session
from ata.reporting.bundles import ExportError, build_bundle, render_csv, render_html, render_json
from ata.reporting.service import ReportService


def _seed(tmp_path: Path) -> Path:
    db_path = tmp_path / "data" / "ata.db"
    runs_dir = tmp_path / "data" / "runs"
    art = runs_dir / "exe_1" / "artifacts"
    art.mkdir(parents=True)
    (art / "console.log").write_text("password=hunter2 token=abc123 safe=yes\n", encoding="utf-8")
    (art / "trace.json").write_text('{"api_key": "topsecret", "ok": true}\n', encoding="utf-8")
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("p", "Alpha", str(tmp_path), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        summary = {
            "status": "failed", "tests_total": 1, "tests_passed": 0, "tests_failed": 1,
            "source_index_hash": "sha256:deadbeef",
            "results": [{"test_id": "t1", "kind": "project_test", "status": "failed", "error": "Assertion failed with token=abc123", "duration_ms": 12}],
        }
        conn.execute(
            "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("exe_1", "p", "failed", "manual", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z",
             json.dumps({"env_key_names": ["API_TOKEN"], "api_token": "supersecret"}), json.dumps(summary)),
        )
        conn.execute(
            "INSERT INTO evidence(id,execution_id,test_id,correlation_id,source,kind,severity,message,ts,payload_json,artifact_path) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("ev1", "exe_1", "t1", "cor1", "browser", "console", "ERROR", "Bearer jwt.token.secret password=hunter2",
             "2026-01-01T00:00:10Z", json.dumps({"cookie": "sid=xyz", "note": "ok"}), "artifacts/console.log"),
        )
        conn.execute(
            "INSERT INTO correlations(id,execution_id,evidence_id,kind,confidence,summary,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("c1", "exe_1", "ev1", "stack_frame", 0.9, "error in handler <script>", "2026-01-01T00:00:20Z"),
        )
        conn.execute(
            "INSERT INTO localization_runs(id,execution_id,project_id,status,summary_json,created_at) "
            "VALUES (?,?,?,?,?,?)",
            ("loc1", "exe_1", "p", "completed", json.dumps({"top": 1}), "2026-01-01T00:00:30Z"),
        )
        conn.execute(
            "INSERT INTO suspects(id,localization_run_id,execution_id,rank,score,file_path,explanation_text,confidence) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("s1", "loc1", "exe_1", 1, 0.87, "src/app.js", "token=abc123 in stack", "high"),
        )
    return db_path


def test_bundle_builds_reproducible_and_redacted(tmp_path: Path):
    db = _seed(tmp_path)
    b1 = build_bundle(db, tmp_path / "data" / "runs", "exe_1")
    b2 = build_bundle(db, tmp_path / "data" / "runs", "exe_1")
    assert b1 == b2
    raw = json.dumps(b1)
    for secret in ("hunter2", "abc123", "topsecret", "supersecret", "jwt.token.secret", "sid=xyz"):
        assert secret not in raw
    assert b1["execution"]["id"] == "exe_1"
    assert b1["snapshot"]["source_index_hash"] == "sha256:deadbeef"
    assert len(b1["results"]) == 1
    assert len(b1["evidence"]) == 1
    assert len(b1["correlations"]) == 1
    assert len(b1["localization"]["suspects"]) == 1
    assert any(a["name"] == "console.log" for a in b1["artifacts"])


def test_bundle_extra_redaction_keys(tmp_path: Path):
    db = _seed(tmp_path)
    with db_session(db) as conn:
        conn.execute("UPDATE evidence SET message = 'tenant_pin=9876 ok' WHERE id = 'ev1'")
    b = build_bundle(db, tmp_path / "data" / "runs", "exe_1", extra_redaction_keys=("tenant_pin",))
    assert "9876" not in json.dumps(b)
    assert "[REDACTED]" in b["evidence"][0]["message"]


def test_bundle_handles_missing_artifacts_honestly(tmp_path: Path):
    db = _seed(tmp_path)
    import shutil
    shutil.rmtree(tmp_path / "data" / "runs" / "exe_1")
    b = build_bundle(db, tmp_path / "data" / "runs", "exe_1")
    assert b["artifacts"] == []
    assert any("artifact" in m.lower() for m in b["missing_evidence"])


def test_render_formats_valid_and_escaped(tmp_path: Path):
    db = _seed(tmp_path)
    b = build_bundle(db, tmp_path / "data" / "runs", "exe_1")
    j = render_json(b)
    assert json.loads(j) == b
    h = render_html(b).decode("utf-8")
    assert "<html" in h.lower() and "http://" not in h and "https://" not in h
    assert "&lt;script&gt;" in h  # correlation summary escaped
    assert "hunter2" not in h
    c = render_csv(b).decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(c)))
    assert len(rows) >= 4
    assert {"record_type", "execution_id", "key", "value"}.issubset(rows[0])
    assert "hunter2" not in c
    assert html.escape("ok") == "ok"


def test_report_service_exports_all_formats_and_enforces_size_cap(tmp_path: Path):
    db = _seed(tmp_path)
    runs = tmp_path / "data" / "runs"
    svc = ReportService(db, runs)
    reports = svc.export("exe_1", ["json", "html", "csv"])
    assert {r["format"] for r in reports} == {"json", "html", "csv"}
    again = svc.export("exe_1", ["json"])[0]
    expected = next(r for r in reports if r["format"] == "json")
    assert again["id"] == expected["id"] and again["sha256"] == expected["sha256"]
    for r in reports:
        path = svc.resolve_report(r["id"])
        assert path.is_file() and path.is_relative_to(runs.resolve())
        assert path.stat().st_size == r["size_bytes"]
    assert len(svc.list_reports("exe_1")) == 3
    with pytest.raises(ExportError):
        svc.export("exe_1", ["json"], max_export_bytes=10)


def test_reports_api_download_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _seed(tmp_path)
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_RETENTION_DAYS", "3650")
    with TestClient(create_app()) as client:
        r = client.post("/api/reports", json={"execution_id": "exe_1", "formats": ["json", "html", "csv"]})
        assert r.status_code == 200
        items = r.json()["reports"]
        assert len(items) == 3
        for item in items:
            dl = client.get(item["download_url"])
            assert dl.status_code == 200
            assert "hunter2" not in dl.text
        assert client.post("/api/reports", json={"execution_id": "exe_1", "formats": ["exe"]}).status_code in (400, 422)
        assert client.post("/api/reports", json={"execution_id": "missing", "formats": ["json"]}).status_code == 404
        assert len(client.get("/api/reports", params={"execution_id": "exe_1"}).json()["reports"]) == 3
        assert client.get("/api/reports/../../etc/passwd/download").status_code in (400, 404)
