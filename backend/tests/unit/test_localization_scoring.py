from __future__ import annotations

from pathlib import Path

from ata.core.db import db_session
from ata.execution.evidence import EvidenceStore
from ata.localization.service import WEIGHTS, LocalizationService


def _seed_db(tmp_path: Path) -> tuple[Path, str]:
    db = tmp_path / "ata.db"
    with db_session(db) as conn:
        conn.execute("INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)", ("prj1", "p", str(tmp_path / "proj"), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
        conn.execute("INSERT INTO project_profiles(id,project_id,adapter_id,created_at,profile_json,summary_json) VALUES (?,?,?,?,?,?)", ("prf1", "prj1", "mern", "2026-01-01T00:00:00+00:00", "{}", "{}"))
        conn.execute("INSERT INTO source_files(id,project_id,profile_id,rel_path,language,size_bytes,sha256,metadata_json) VALUES (?,?,?,?,?,?,?,?)", ("fil1", "prj1", "prf1", "server/routes/users.js", "javascript", 1, "x", "{}"))
        conn.execute("INSERT INTO symbols(id,project_id,profile_id,source_file_id,kind,name,start_line,end_line,signature,exported,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)", ("sym1", "prj1", "prf1", "fil1", "function", "getUser", 10, 30, "()", 1, "{}"))
        conn.execute("INSERT INTO surfaces(id,project_id,profile_id,kind,method,path,name,source_file_id,symbol_id,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?)", ("srf1", "prj1", "prf1", "api_endpoint", "GET", "/api/users/:id", "getUser", "fil1", "sym1", "{}"))
        conn.execute("INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) VALUES (?,?,?,?,?,?,?,?)", ("exe1", "prj1", "failed", "manual", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00", "{}", "{}"))
    (tmp_path / "proj" / "server" / "routes").mkdir(parents=True)
    (tmp_path / "proj" / "server" / "routes" / "users.js").write_text("const x=1\n" * 40, encoding="utf-8")
    store = EvidenceStore(db, tmp_path / "runs")
    # failing test implicates getUser via stack
    store.add({"execution_id": "exe1", "test_id": "t_fail", "source": "backend", "kind": "stack_trace", "severity": "ERROR", "message": "TypeError: boom", "stack_trace": "Error: boom\n    at getUser (/tmp/ata-workspace/server/routes/users.js:20:5)\n"})
    store.add({"execution_id": "exe1", "test_id": "t_fail", "source": "api", "kind": "http_exchange", "severity": "ERROR", "message": "GET /api/users/1 -> 500", "payload": {"method": "GET", "path": "/api/users/1", "status_code": 500}})
    # passing test has no implication for same symbol
    store.add({"execution_id": "exe1", "test_id": "t_pass", "source": "api", "kind": "http_exchange", "severity": "INFO", "message": "GET /health -> 200", "payload": {"method": "GET", "path": "/health", "status_code": 200}})
    return db, "exe1"


def test_localization_ranks_mapped_symbol_and_persists_scores(tmp_path: Path) -> None:
    db, execution_id = _seed_db(tmp_path)
    svc = LocalizationService(db)
    result = svc.compute_for_execution(execution_id, alpha=0.5, force=True)
    assert result["run"]["status"] == "ok"
    assert result["suspects"]
    top = result["suspects"][0]
    assert top["file_path"] == "server/routes/users.js"
    assert top["symbol_name"] == "getUser"
    assert top["score_components"]["ochiai"] > 0
    assert top["score_components"]["combined"] == top["score"]
    assert "evidence-based suspect ranking" in top["explanation_text"]
    assert top["evidence_links"]

    # persisted and reproducible
    again = svc.compute_for_execution(execution_id, alpha=0.5, force=True)
    assert [s["symbol_name"] for s in again["suspects"]] == [s["symbol_name"] for s in result["suspects"]]
    assert [s["score"] for s in again["suspects"]] == [s["score"] for s in result["suspects"]]


def test_zero_denominator_is_safe(tmp_path: Path) -> None:
    db = tmp_path / "ata.db"
    with db_session(db) as conn:
        conn.execute("INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)", ("prj1", "p", str(tmp_path), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
        conn.execute("INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) VALUES (?,?,?,?,?,?,?,?)", ("exe1", "prj1", "passed", "manual", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00", "{}", "{}"))
    store = EvidenceStore(db, tmp_path / "runs")
    store.add({"execution_id": "exe1", "test_id": "t1", "source": "api", "kind": "status", "severity": "INFO", "message": "ok"})
    result = LocalizationService(db).compute_for_execution("exe1", force=True)
    assert result["run"]["status"] == "no_source_index" or result["suspects"] == []


def test_combined_uses_documented_weights() -> None:
    assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9
    assert WEIGHTS["stack_signal"] > WEIGHTS["frequency"]


def test_b1_baseline_score_ignores_non_browser_network_links(tmp_path: Path) -> None:
    db, execution_id = _seed_db(tmp_path)
    result = LocalizationService(db).compute_for_execution(execution_id, force=True)
    top = next(s for s in result["suspects"] if s["symbol_name"] == "getUser")
    # API http_to_endpoint_handler maps to the handler; B1 must see browser evidence only.
    assert any(c["kind"] == "http_to_endpoint_handler" for c in result["correlations"])
    assert top["baseline_scores"]["B1_browser_only"] == 0.0
