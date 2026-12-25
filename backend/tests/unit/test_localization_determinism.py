from __future__ import annotations

from pathlib import Path

from ata.core.db import db_session
from ata.execution.evidence import EvidenceStore
from ata.localization.service import LocalizationService


def _seed(tmp_path: Path) -> tuple[Path, str]:
    db = tmp_path / "ata.db"
    with db_session(db) as conn:
        conn.execute("INSERT INTO projects(id,name,root_path,created_at,updated_at) VALUES (?,?,?,?,?)", ("prj1", "p", str(tmp_path / "proj"), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
        conn.execute("INSERT INTO project_profiles(id,project_id,adapter_id,created_at,profile_json,summary_json) VALUES (?,?,?,?,?,?)", ("prf1", "prj1", "mern", "2026-01-01T00:00:00+00:00", "{}", "{}"))
        conn.execute("INSERT INTO source_files(id,project_id,profile_id,rel_path,language,size_bytes,sha256,metadata_json) VALUES (?,?,?,?,?,?,?,?)", ("f1", "prj1", "prf1", "server/app.js", "javascript", 1, "x", "{}"))
        conn.execute("INSERT INTO source_files(id,project_id,profile_id,rel_path,language,size_bytes,sha256,metadata_json) VALUES (?,?,?,?,?,?,?,?)", ("f2", "prj1", "prf1", "server/routes/users.js", "javascript", 1, "x", "{}"))
        conn.execute("INSERT INTO symbols(id,project_id,profile_id,source_file_id,kind,name,start_line,end_line,signature,exported,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)", ("s1", "prj1", "prf1", "f1", "function", "mount", 1, 10, "()", 1, "{}"))
        conn.execute("INSERT INTO symbols(id,project_id,profile_id,source_file_id,kind,name,start_line,end_line,signature,exported,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)", ("s2", "prj1", "prf1", "f2", "function", "getUser", 1, 20, "()", 1, "{}"))
        conn.execute("INSERT INTO surfaces(id,project_id,profile_id,kind,method,path,name,source_file_id,symbol_id,metadata_json) VALUES (?,?,?,?,?,?,?,?,?,?)", ("r1", "prj1", "prf1", "api_endpoint", "GET", "/api/users/:id", "getUser", "f2", "s2", "{}"))
        conn.execute("INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) VALUES (?,?,?,?,?,?,?,?)", ("exe1", "prj1", "failed", "manual", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00", "{}", "{}"))
    proj = tmp_path / "proj"
    (proj / "server" / "routes").mkdir(parents=True)
    (proj / "server" / "app.js").write_text("function mount(){}\n", encoding="utf-8")
    (proj / "server" / "routes" / "users.js").write_text("function getUser(){}\n", encoding="utf-8")
    store = EvidenceStore(db, tmp_path / "runs")
    store.add({"execution_id": "exe1", "test_id": "t1", "source": "backend", "kind": "stack_trace", "severity": "ERROR", "message": "boom", "stack_trace": "Error: boom\n    at getUser (/tmp/ata-workspace/server/routes/users.js:2:1)\n"})
    store.add({"execution_id": "exe1", "test_id": "t1", "source": "api", "kind": "http_exchange", "severity": "ERROR", "message": "GET /api/users/2 -> 500", "payload": {"method": "GET", "path": "/api/users/2", "status_code": 500}})
    return db, "exe1"


def test_scores_are_deterministic_and_baselines_present(tmp_path: Path) -> None:
    db, eid = _seed(tmp_path)
    svc = LocalizationService(db)
    a = svc.compute_for_execution(eid, force=True)
    b = svc.compute_for_execution(eid, force=True)
    assert [(s["rank"], s["file_path"], s["symbol_name"], s["score"]) for s in a["suspects"]] == [(s["rank"], s["file_path"], s["symbol_name"], s["score"]) for s in b["suspects"]]
    top = a["suspects"][0]
    assert top["baseline_scores"]["B3_ochiai_only"] >= 0
    assert top["baseline_scores"]["B5_combined"] == top["score"]
    assert "B1_browser_only" in top["baseline_scores"]
