"""Phase 4: evidence retention and filesystem-boundary cleanup."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ata.core.config.settings import Settings
from ata.core.db.connection import db_session
from ata.core.retention import apply_retention, cleanup_execution


def _setup(tmp_path: Path, count: int = 5) -> Settings:
    s = Settings(data_dir=tmp_path / "data", retention_days=10, retention_max_runs=3)
    s.ensure_dirs()
    with db_session(s.db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("p", "P", str(tmp_path), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        for i in range(1, count + 1):
            eid = f"exe_{i}"
            d = s.runs_dir / eid / "artifacts"
            d.mkdir(parents=True)
            (d / "out.txt").write_text("evidence", encoding="utf-8")
            ts = f"2026-01-{i:02d}T00:00:00Z"
            conn.execute(
                "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,summary_json) "
                "VALUES (?,?,?,?,?,?,?)",
                (eid, "p", "failed", "manual", ts, ts, "{}"),
            )
            conn.execute(
                "INSERT INTO evidence(id,execution_id,correlation_id,source,kind,message,ts) VALUES (?,?,?,?,?,?,?)",
                (f"ev_{i}", eid, f"cor_{i}", "system", "log", "m", ts),
            )
    (s.data_dir / "settings.json").write_text(json.dumps({"retention_days": 10}), encoding="utf-8")
    return s


def test_cleanup_execution_only_removes_approved_child(tmp_path: Path):
    s = _setup(tmp_path, 2)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    for bad in ("../outside", "/etc/passwd", "exe_1/../../outside", ".", "..", "exe_1\\..\\outside"):
        with pytest.raises(ValueError):
            cleanup_execution(s, bad)
    assert (outside / "keep.txt").read_text() == "keep"
    assert (s.runs_dir / "exe_1").is_dir()
    res = cleanup_execution(s, "exe_1")
    assert res["deleted"] is True
    assert not (s.runs_dir / "exe_1").exists()
    assert (s.runs_dir / "exe_2").is_dir()
    assert (s.data_dir / "settings.json").exists()
    assert (s.data_dir / "ata.db").exists()
    with db_session(s.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM executions WHERE id='exe_1'").fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM evidence WHERE execution_id='exe_1'").fetchone()["n"] == 0


def test_cleanup_refuses_symlink_escape(tmp_path: Path):
    s = _setup(tmp_path, 1)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = s.runs_dir / "exe_link"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        cleanup_execution(s, "exe_link")
    assert (outside / "secret.txt").exists()


def test_apply_retention_enforces_days_and_max_runs(tmp_path: Path):
    s = _setup(tmp_path, 6)
    result = apply_retention(s, now="2026-01-06T00:00:00Z")
    assert result["deleted_count"] >= 3
    with db_session(s.db_path) as conn:
        remaining = [r["id"] for r in conn.execute("SELECT id FROM executions ORDER BY started_at, id")]
    assert "exe_6" in remaining
    assert "exe_1" not in remaining
    assert len(remaining) <= s.retention_max_runs
    for eid in ["exe_1", "exe_2"]:
        assert not (s.runs_dir / eid).exists()
    assert (s.data_dir / "settings.json").exists()
    assert (s.data_dir / "ata.db").exists()
    assert (tmp_path / "outside" if (tmp_path / "outside").exists() else s.data_dir).exists()


def test_apply_retention_deletes_by_age(tmp_path: Path):
    s = Settings(data_dir=tmp_path / "data", retention_days=2, retention_max_runs=100)
    s.ensure_dirs()
    with db_session(s.db_path) as conn:
        for eid, ts in (("old", "2026-01-01T00:00:00Z"), ("new", "2026-01-10T00:00:00Z")):
            d = s.runs_dir / eid
            d.mkdir(parents=True)
            (d / "x.txt").write_text("x", encoding="utf-8")
            conn.execute(
                "INSERT INTO executions(id,status,trigger,started_at,summary_json) VALUES (?,?,?,?,?)",
                (eid, "passed", "manual", ts, "{}"),
            )
    res = apply_retention(s, now="2026-01-10T00:00:00Z")
    assert res["deleted_count"] == 1
    assert not (s.runs_dir / "old").exists()
    assert (s.runs_dir / "new").is_dir()
