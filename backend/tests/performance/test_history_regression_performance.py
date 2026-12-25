"""Phase 4 performance, memory, and retention/reliability checks on larger datasets."""

from __future__ import annotations

import json
import time
import tracemalloc
from pathlib import Path

from ata.core.config.settings import Settings
from ata.core.db.connection import db_session
from ata.core.retention import apply_retention, cleanup_execution
from ata.history.service import HistoryService
from ata.reporting.bundles import build_bundle, render


def _seed_large(data: Path, *, count: int = 300, tests_per_run: int = 8) -> list[str]:
    db = data / "ata.db"
    runs = data / "runs"
    runs.mkdir(parents=True)
    ids = []
    with db_session(db) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("p_big", "Big", str(data), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        for i in range(count):
            eid = f"exe_{i:04d}"
            ids.append(eid)
            from datetime import UTC, datetime, timedelta

            day = (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=i)).strftime("%Y-%m-%d")
            ts = f"{day}T00:00:00Z"
            results = []
            for t in range(tests_per_run):
                status = "passed" if (t + i) % 5 else "failed"
                results.append(
                    {"test_id": f"t{t}", "kind": "project_test", "status": status, "duration_ms": 10 + t, "error": ""}
                )
            summary = {
                "status": "failed" if i % 5 == 0 else "passed",
                "tests_total": tests_per_run,
                "tests_passed": sum(r["status"] == "passed" for r in results),
                "tests_failed": sum(r["status"] == "failed" for r in results),
                "source_index_hash": "sha256:abc",
                "results": results,
            }
            conn.execute(
                "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (eid, "p_big", summary["status"], "manual", ts, ts, json.dumps({"profile": "mern"}), json.dumps(summary)),
            )
            if i < 5:
                art = runs / eid / "artifacts"
                art.mkdir(parents=True)
                (art / "console.log").write_text("password=hunter2 ok=true\n", encoding="utf-8")
    return ids


def test_history_and_regression_scale_with_bounded_latency_and_memory(tmp_path: Path) -> None:
    data = tmp_path / "data"
    ids = _seed_large(data)
    svc = HistoryService(data / "ata.db")

    t0 = time.perf_counter()
    page = svc.list_executions(project_id="p_big", status="failed", q="exe_02", limit=50, offset=0)
    list_s = time.perf_counter() - t0
    assert list_s < 2.0, list_s
    assert page["total"] >= 1
    assert len(page["items"]) <= 50

    t0 = time.perf_counter()
    reg = svc.compare(ids[-1], window=20)
    compare_s = time.perf_counter() - t0
    assert compare_s < 2.0, compare_s
    assert reg["deterministic"] is True
    assert set(reg["counts"]) >= {"new_fail", "fixed", "persistent", "flaky_candidate"}

    tracemalloc.start()
    try:
        for _ in range(5):
            svc.list_executions(project_id="p_big", limit=200)
            svc.compare(ids[-1], window=20)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 40_000_000, peak

    t0 = time.perf_counter()
    detail = svc.get_execution(ids[-1])
    assert time.perf_counter() - t0 < 1.0
    assert len(detail["results"]) == 8


def test_export_reliability_and_retention_enforce_bounds(tmp_path: Path) -> None:
    data = tmp_path / "data"
    ids = _seed_large(data, count=12, tests_per_run=4)
    outside = tmp_path / "keep"
    outside.mkdir()
    (outside / "important.txt").write_text("do not delete", encoding="utf-8")

    bundle = build_bundle(data / "ata.db", data / "runs", ids[-1], max_export_bytes=10_000_000)
    for fmt in ("json", "html", "csv"):
        out = render(fmt, bundle)
        text = out.decode("utf-8") if isinstance(out, bytes) else out
        assert "hunter2" not in text
        assert len(text.encode("utf-8")) < 10_000_000
    assert build_bundle(data / "ata.db", data / "runs", ids[-1]) == bundle

    settings = Settings(data_dir=data, retention_days=30, retention_max_runs=5)
    res = apply_retention(settings, now="2026-12-25T00:00:00Z")
    assert res["deleted_count"] == 7, res
    with db_session(data / "ata.db") as conn:
        remaining = [r["id"] for r in conn.execute("SELECT id FROM executions ORDER BY started_at DESC, id DESC")]
    assert set(remaining) == set(ids[-5:])
    assert (outside / "important.txt").read_text(encoding="utf-8") == "do not delete"
    assert all(not (data / "runs" / old).exists() for old in ids[:-5])

    target = data / "runs" / ids[0]
    assert not target.exists()
    cleanup_execution(settings, ids[-1])
    assert not (data / "runs" / ids[-1]).exists()
    with db_session(data / "ata.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 4

    age_data = tmp_path / "age"
    age_ids = _seed_large(age_data, count=20, tests_per_run=2)
    age_res = apply_retention(Settings(data_dir=age_data, retention_days=7, retention_max_runs=100), now="2026-12-25T00:00:00Z")
    assert age_res["deleted_count"] == 17, age_res
    assert all(not (age_data / "runs" / old).exists() for old in age_ids[:17])
    with db_session(age_data / "ata.db") as conn:
        assert [r["id"] for r in conn.execute("SELECT id FROM executions ORDER BY id")] == age_ids[17:]
