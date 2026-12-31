from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from ata.api.app import create_app
from ata.core.logging.logger import reset_logging
from ata.core.logging.redaction import redact_event_dict

BASE = (Path(__file__).resolve().parents[1] / "evaluation" / "base").resolve()


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_API_PORT", "18170")
    monkeypatch.setenv("ATA_DASHBOARD_PORT", "13170")
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(BASE))
    reset_logging()
    return TestClient(create_app())


def test_test_suite_generate_and_validate_endpoints(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        pid = client.post("/api/projects", json={"root_path": str(BASE), "name": "demo"}).json()["project"]["id"]
        client.post(f"/api/projects/{pid}/analyze")
        gen = client.post("/api/test-suite/generate", json={"project_id": pid})
        assert gen.status_code == 200
        body = gen.json()
        assert body["stability"]["stable"] is True
        assert body["adapter"]["contract_version"] == "1.0.0"
        assert len(body["specs"]) >= 12
        ids = [s["spec_id"] for s in body["specs"]]
        assert ids == [s["spec_id"] for s in client.post("/api/test-suite/generate", json={"project_id": pid}).json()["specs"]]

        assert client.get("/api/test-suite/specs", params={"project_id": pid}).status_code == 200
        assert client.get(f"/api/test-suite/specs/{ids[0]}").status_code == 200
        val = client.post("/api/test-suite/validate", json={"project_id": pid}).json()
        assert val["adapter_ok"] is True and val["validated"] == len(ids)
        runs = client.get("/api/test-suite/runs", params={"project_id": pid}).json()["items"]
        assert {r["action"] for r in runs} >= {"generate", "validate"}


def test_redaction_preserves_repeated_shared_sibling_values():
    server = {"command": ["/usr/bin/node", "server/app.js"], "port": 18080}
    tests = [{"test_id": f"t{i}", "server": server} for i in range(3)]
    out = redact_event_dict({"tests": tests})
    for row in out["tests"]:
        assert row["server"] == {"command": ["/usr/bin/node", "server/app.js"], "port": 18080}


def test_generated_spec_inline_test_rejects_noncanonical_spec(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        pid = client.post("/api/projects", json={"root_path": str(BASE), "name": "demo"}).json()["project"]["id"]
        client.post(f"/api/projects/{pid}/analyze")
        gen = client.post("/api/test-suite/generate", json={"project_id": pid}).json()
        spec = gen["specs"][0]["spec"]
        test = {
            "id": "gen_bad", "test_id": gen["specs"][0]["spec_id"], "kind": "generated_spec",
            "name": "bad", "base_port": 19199, "target": {"spec": {**spec, "spec_id": "gt_tampered"}},
        }
        r = client.post("/api/executions", json={"project_id": pid, "inline_tests": [test]})
        assert r.status_code == 400
