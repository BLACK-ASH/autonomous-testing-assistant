"""Phase 4: persistent execution history + deterministic regression comparison."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.db.connection import db_session
from ata.history.service import HistoryService, normalize_outcome


def _seed_execution(
    conn,
    exec_id: str,
    *,
    project_id: str = "proj_a",
    status: str = "failed",
    started_at: str,
    results: list[tuple[str, str, str]] | None = None,
    trigger: str = "manual",
) -> None:
    summary = {
        "status": status,
        "tests_total": len(results or []),
        "tests_passed": sum(1 for _, _, s in (results or []) if s == "passed"),
        "tests_failed": sum(1 for _, _, s in (results or []) if s != "passed"),
        "results": [
            {"test_id": tid, "kind": kind, "status": st, "duration_ms": 10}
            for tid, kind, st in (results or [])
        ],
    }
    conn.execute(
        "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (exec_id, project_id, status, trigger, started_at, started_at, "{}", json.dumps(summary)),
    )
    conn.execute(
        "INSERT INTO evidence(id,execution_id,test_id,correlation_id,source,kind,severity,message,ts) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (f"ev_{exec_id}", exec_id, None, f"cor_{exec_id}", "system", "summary", "INFO", f"run {exec_id}", started_at),
    )


@pytest.fixture
def seeded_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "data" / "ata.db"
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("proj_a", "Alpha", str(tmp_path), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("proj_b", "Beta", str(tmp_path), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        # Chronological order by started_at; insertion order deliberately scrambled.
        _seed_execution(
            conn, "e4", started_at="2026-01-04T00:00:00Z", status="failed",
            results=[("t_new", "project_test", "passed"), ("t_persist", "project_test", "failed"), ("t_fixed", "project_test", "failed"), ("t_flaky", "browser_flow", "passed")],
        )
        _seed_execution(
            conn, "e1", started_at="2026-01-01T00:00:00Z", status="failed",
            results=[("t_persist", "project_test", "failed"), ("t_fixed", "project_test", "failed"), ("t_flaky", "browser_flow", "passed")],
        )
        _seed_execution(
            conn, "e3", started_at="2026-01-03T00:00:00Z", status="failed",
            results=[("t_new", "project_test", "passed"), ("t_persist", "project_test", "failed"), ("t_fixed", "project_test", "failed"), ("t_flaky", "browser_flow", "failed")],
        )
        _seed_execution(
            conn, "e2", started_at="2026-01-02T00:00:00Z", status="failed",
            results=[("t_new", "project_test", "passed"), ("t_persist", "project_test", "failed"), ("t_fixed", "project_test", "failed"), ("t_flaky", "browser_flow", "passed")],
        )
        _seed_execution(
            conn, "e5", started_at="2026-01-05T00:00:00Z", status="passed",
            results=[("t_new", "project_test", "failed"), ("t_persist", "project_test", "failed"), ("t_fixed", "project_test", "passed"), ("t_flaky", "browser_flow", "failed")],
        )
        _seed_execution(
            conn, "e_other", started_at="2026-01-06T00:00:00Z", project_id="proj_b", status="passed",
            results=[("t_new", "project_test", "passed")], trigger="regression",
        )
    return db_path


def test_history_list_filters_and_ordering(seeded_db: Path):
    svc = HistoryService(seeded_db)
    rows = svc.list_executions()["items"]
    assert [r["id"] for r in rows] == ["e_other", "e5", "e4", "e3", "e2", "e1"]
    page = svc.list_executions(project_id="proj_a", limit=2, offset=1)
    assert len(page["items"]) == 2
    assert page["total"] == 5
    assert page["items"][0]["id"] == "e4"
    assert [r["id"] for r in svc.list_executions(status="passed")["items"]] == ["e_other", "e5"]
    assert [r["id"] for r in svc.list_executions(trigger="regression")["items"]] == ["e_other"]
    assert [r["id"] for r in svc.list_executions(since="2026-01-03T00:00:00Z", until="2026-01-04T59:59:59Z")["items"]] == ["e4", "e3"]
    assert [r["id"] for r in svc.list_executions(q="e5")["items"]] == ["e5"]


def test_history_detail_includes_results_and_evidence(seeded_db: Path):
    svc = HistoryService(seeded_db)
    detail = svc.get_execution("e5")
    assert detail["id"] == "e5"
    assert detail["project_id"] == "proj_a"
    assert detail["tests_total"] == 4
    assert detail["tests_passed"] == 1
    assert len(detail["results"]) == 4
    assert detail["evidence_count"] == 1
    assert detail["started_at"] == "2026-01-05T00:00:00Z"


def test_regression_classification_and_determinism(seeded_db: Path):
    svc = HistoryService(seeded_db)
    first = svc.compare("e5", base_id="e4")
    second = svc.compare("e5", base_id="e4")
    assert first == second
    by_test = {c["test_id"]: c for c in first["classifications"]}
    assert by_test["t_new"]["classification"] == "new_fail"
    assert by_test["t_fixed"]["classification"] == "fixed"
    assert by_test["t_persist"]["classification"] == "persistent"
    assert by_test["t_flaky"]["classification"] == "flaky_candidate"
    assert by_test["t_flaky"]["flips"] >= 2
    assert first["counts"] == {"new_fail": 1, "fixed": 1, "persistent": 1, "flaky_candidate": 1}
    assert first["baseline"]["id"] == "e4"
    assert first["target"]["id"] == "e5"


def test_regression_default_baseline_and_window(seeded_db: Path):
    svc = HistoryService(seeded_db)
    report = svc.compare("e5", window=5)
    assert report["baseline"]["id"] == "e4"
    assert [e["id"] for e in report["window"]] == ["e1", "e2", "e3", "e4", "e5"]
    assert report["counts"]["new_fail"] == 1


def test_regression_handles_incomplete_evidence_honestly(tmp_path: Path):
    db_path = tmp_path / "data" / "ata.db"
    with db_session(db_path) as conn:
        conn.execute(
            "INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("p", "P", str(tmp_path), "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        _seed_execution(conn, "a", project_id="p", started_at="2026-01-01T00:00:00Z", results=[("t1", "project_test", "passed")])
        _seed_execution(conn, "b", project_id="p", started_at="2026-01-02T00:00:00Z", status="cancelled", results=[])
        _seed_execution(conn, "c", project_id="p", started_at="2026-01-03T00:00:00Z", status="blocked", results=[])
    report = HistoryService(db_path).compare("c", base_id="b")
    assert report["classifications"] == []
    assert "b" in report["incomplete_executions"]
    assert "c" in report["incomplete_executions"]
    assert report["evidence_complete"] is False

    # Partial test evidence: only tests present in both baseline and target are classified.
    with db_session(db_path) as conn:
        _seed_execution(conn, "d", project_id="p", started_at="2026-01-04T00:00:00Z", results=[("t1", "project_test", "failed"), ("t2", "project_test", "passed")])
    report = HistoryService(db_path).compare("d", base_id="a")
    assert [c["test_id"] for c in report["classifications"]] == ["t1"]
    assert report["classifications"][0]["classification"] == "new_fail"
    assert "t2" in report["incomplete_tests"]


def test_normalize_outcome_maps_statuses():
    assert normalize_outcome("passed") == "pass"
    assert normalize_outcome("failed") == "fail"
    assert normalize_outcome("error") == "fail"
    assert normalize_outcome("timeout") == "fail"
    assert normalize_outcome("skipped") is None
    assert normalize_outcome("cancelled") is None


def test_history_and_regression_api(seeded_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_RETENTION_DAYS", "3650")
    with TestClient(create_app()) as client:
        hist = client.get("/api/history", params={"project_id": "proj_a", "limit": 2})
        assert hist.status_code == 200
        assert hist.json()["total"] == 5
        assert len(hist.json()["items"]) == 2
        detail = client.get("/api/history/e5")
        assert detail.status_code == 200
        assert detail.json()["id"] == "e5"
        reg = client.get("/api/history/regression", params={"target_id": "e5", "base_id": "e4"})
        assert reg.status_code == 200
        assert reg.json()["counts"]["new_fail"] == 1
        assert client.get("/api/history/regression", params={"target_id": "missing"}).status_code == 404
        assert client.get("/api/history", params={"limit": 99999}).status_code in (400, 422)
        assert client.get("/api/history", params={"q": "' OR 1=1 --"}).status_code == 200
