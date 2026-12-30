"""Phase 6: retention cascades all execution-linked rows and files safely."""

from __future__ import annotations

from pathlib import Path

import pytest

from ata.core.config.settings import Settings
from ata.core.db import db_session
from ata.core.retention import apply_retention, cleanup_execution

CHILD_TABLES = ("evidence", "correlations", "localization_runs", "suspects", "reports", "execution_queue")


def _seed_full_execution(settings: Settings, eid: str, ts: str) -> Path:
    reports_dir = settings.runs_dir / eid / "reports"
    reports_dir.mkdir(parents=True)
    report_file = reports_dir / "rpt_test.json"
    report_file.write_text('{"redacted": true}', encoding="utf-8")
    with db_session(settings.db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("prj_ret", "p", str(settings.data_dir), ts, ts),
        )
        conn.execute(
            "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at) VALUES (?,?,?,?,?,?)",
            (eid, "prj_ret", "failed", "manual", ts, ts),
        )
        conn.execute(
            "INSERT INTO execution_queue(execution_id,state,enqueued_at,finished_at) VALUES (?, 'completed', ?, ?)",
            (eid, ts, ts),
        )
        conn.execute(
            "INSERT INTO evidence(id,execution_id,correlation_id,source,kind,ts) VALUES (?,?,?,?,?,?)",
            (f"ev_{eid}", eid, f"cor_{eid}", "system", "status", ts),
        )
        conn.execute(
            "INSERT INTO correlations(id,execution_id,evidence_id,kind,created_at) VALUES (?,?,?,?,?)",
            (f"cor_{eid}", eid, f"ev_{eid}", "test_failure", ts),
        )
        conn.execute(
            "INSERT INTO localization_runs(id,execution_id,project_id,status,created_at) VALUES (?,?,?,?,?)",
            (f"loc_{eid}", eid, "prj_ret", "completed", ts),
        )
        conn.execute(
            "INSERT INTO suspects(id,localization_run_id,execution_id,rank,score,file_path) VALUES (?,?,?,?,?,?)",
            (f"sus_{eid}", f"loc_{eid}", eid, 1, 0.9, "server.js"),
        )
        conn.execute(
            "INSERT INTO reports(id,execution_id,project_id,kind,format,path,created_at) VALUES (?,?,?,?,?,?,?)",
            (f"rpt_{eid}", eid, "prj_ret", "evidence_bundle", "json", f"{eid}/reports/rpt_test.json", ts),
        )
    return report_file


def _assert_zero_orphans(settings: Settings, eid: str) -> None:
    with db_session(settings.db_path) as conn:
        for table in CHILD_TABLES:
            col = "execution_id" if table != "execution_queue" else "execution_id"
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {col}=?", (eid,)).fetchone()["n"]
            assert n == 0, f"orphaned {table} rows for {eid}"
        assert conn.execute("SELECT COUNT(*) AS n FROM executions WHERE id=?", (eid,)).fetchone()["n"] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cleanup_execution_cascades_all_rows_and_report_files(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", retention_days=10, retention_max_runs=10)
    settings.ensure_dirs()
    report_file = _seed_full_execution(settings, "exe_full", "2026-01-01T00:00:00+00:00")
    keep_dir = settings.runs_dir / "exe_keep" / "artifacts"
    keep_dir.mkdir(parents=True)
    (keep_dir / "keep.txt").write_text("keep", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("outside", encoding="utf-8")

    assert cleanup_execution(settings, "exe_full") == {"execution_id": "exe_full", "deleted": True}
    _assert_zero_orphans(settings, "exe_full")
    assert not report_file.exists()
    assert not (settings.runs_dir / "exe_full").exists()
    assert (keep_dir / "keep.txt").read_text() == "keep"
    assert (outside / "keep.txt").read_text() == "outside"


def test_cleanup_removes_db_rows_before_filesystem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings = Settings(data_dir=tmp_path / "data", retention_days=10, retention_max_runs=10)
    settings.ensure_dirs()
    _seed_full_execution(settings, "exe_full", "2026-01-01T00:00:00+00:00")

    def _fail_rmtree(_path: Path) -> None:
        raise OSError("simulated filesystem failure")

    monkeypatch.setattr("ata.core.retention.shutil.rmtree", _fail_rmtree)
    with pytest.raises(OSError):
        cleanup_execution(settings, "exe_full")
    _assert_zero_orphans(settings, "exe_full")


def test_apply_retention_leaves_no_orphaned_child_rows(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", retention_days=2, retention_max_runs=1)
    settings.ensure_dirs()
    _seed_full_execution(settings, "exe_old", "2026-01-01T00:00:00+00:00")
    _seed_full_execution(settings, "exe_new", "2026-01-10T00:00:00+00:00")
    result = apply_retention(settings, now="2026-01-10T00:00:00+00:00")
    assert "exe_old" in result["deleted"]
    _assert_zero_orphans(settings, "exe_old")
    assert not (settings.runs_dir / "exe_old").exists()
    assert (settings.runs_dir / "exe_new" / "reports" / "rpt_test.json").is_file()
    with db_session(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM reports WHERE execution_id='exe_new'").fetchone()["n"] == 1
