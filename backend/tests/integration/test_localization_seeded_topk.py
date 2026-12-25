from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.execution.evidence import EvidenceStore

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mern_localization_app"


def test_seeded_defect_topk_is_deterministic(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    app = create_app()
    with TestClient(app) as client:
        project = client.post("/api/projects", json={"root_path": str(FIXTURE), "name": "mern-loc"}).json()["project"]
        analysis = client.post(f"/api/projects/{project['id']}/analyze").json()["analysis"]
        assert any(s["name"] == "getUser" for s in analysis["symbols"])

        # Controlled execution with one failing and one passing test implicating the seeded defect.
        store = EvidenceStore(tmp_path / "data" / "ata.db", tmp_path / "data" / "runs")
        from ata.core.db import db_session
        with db_session(tmp_path / "data" / "ata.db") as conn:
            conn.execute(
                "INSERT INTO executions(id,project_id,status,trigger,started_at,finished_at,config_snapshot_json,summary_json) VALUES (?,?,?,?,?,?,?,?)",
                ("exe_seed", project["id"], "failed", "manual", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00", "{}", "{}"),
            )
        store.add({"execution_id": "exe_seed", "test_id": "t_fail", "source": "backend", "kind": "stack_trace", "severity": "ERROR", "message": "TypeError: Cannot read properties of undefined (reading 'name')", "stack_trace": "TypeError: boom\n    at getUser (/tmp/ata-workspace/server/routes/users.js:3:25)\n    at mount (/tmp/ata-workspace/server/app.js:4:3)\n"})
        store.add({"execution_id": "exe_seed", "test_id": "t_fail", "source": "api", "kind": "http_exchange", "severity": "ERROR", "message": "GET /api/users/2 -> 500", "payload": {"method": "GET", "path": "/api/users/2", "status_code": 500}})
        store.add({"execution_id": "exe_seed", "test_id": "t_pass", "source": "api", "kind": "http_exchange", "severity": "INFO", "message": "GET /api/health -> 200", "payload": {"method": "GET", "path": "/api/health", "status_code": 200}})

        loc1 = client.get("/api/executions/exe_seed/localization").json()["localization"]
        loc2 = client.post("/api/executions/exe_seed/localization?force=true").json()["localization"]

        assert loc1["run"]["status"] == "ok"
        assert loc1["suspects"][0]["symbol_name"] == "getUser"
        assert loc1["suspects"][0]["file_path"] == "server/routes/users.js"
        assert loc1["suspects"][0]["rank"] == 1
        assert [(s["rank"], s["symbol_name"], s["score"]) for s in loc1["suspects"]] == [(s["rank"], s["symbol_name"], s["score"]) for s in loc2["suspects"]]

        err = client.get("/api/executions/exe_seed/errors?include_correlation=true").json()["items"]
        assert any(item.get("correlations") for item in err)
