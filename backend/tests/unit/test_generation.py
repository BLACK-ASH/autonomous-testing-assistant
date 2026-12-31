from __future__ import annotations

from pathlib import Path

import pytest

from ata.core.config.settings import load_settings
from ata.generation.spec import GeneratedTestSpec, SpecValidationError, stable_spec_id
from ata.generation.strategies import generate_specs
from ata.generation.validation import (
    adapter_validation,
    stability_gate,
    validate_generated_specs,
)
from ata.projects import adapters
from ata.projects.repository import ProjectRepository

BASE = Path(__file__).resolve().parents[1] / "evaluation" / "base"


def _analysis(root: Path) -> dict:
    from ata.analysis.source_index import index_project

    idx = index_project(root)
    return {
        "profile_id": "prf_test",
        "adapter_id": "mern",
        "supported": True,
        "source_files": [{"id": f.id, "rel_path": f.rel_path} for f in idx.files],
        "symbols": [
            {"id": s.id, "name": s.name, "kind": s.kind, "source_file_id": s.source_file_id, "metadata": s.metadata}
            for s in idx.symbols
        ],
        "surfaces": [
            {"id": s.id, "kind": s.kind, "method": s.method, "path": s.path, "name": s.name,
             "source_file_id": s.source_file_id, "symbol_id": s.symbol_id, "metadata": s.metadata}
            for s in idx.surfaces
        ],
    }


def _spec(**overrides):
    steps = [{"id": "step_1", "action": "http_request", "method": "GET", "path": "/api/health",
              "assertions": [{"type": "status_code", "op": "eq", "expected": 200}]}]
    data = {
        "generation": "T0", "kind": "api_step_test", "name": "health",
        "inputs": {"method": "GET", "path": "/api/health"},
        "steps": steps, "assertions": [],
        "provenance": {"strategy": "T0", "adapter_id": "mern", "adapter_contract_version": adapters.ADAPTER_CONTRACT_VERSION},
        "target_surface": {"kind": "api_endpoint", "method": "GET", "path": "/api/health", "name": "health", "source_file": "server/app.js"},
    }
    data.update(overrides)
    return data


def test_spec_id_is_canonical_and_independent_of_profile():
    a = GeneratedTestSpec.create(**_spec())
    b = GeneratedTestSpec.create(**_spec(provenance={"strategy": "T0", "adapter_id": "mern",
                                                  "adapter_contract_version": adapters.ADAPTER_CONTRACT_VERSION,
                                                  "profile_id": "prf_other"}))
    assert a.spec_id == b.spec_id == stable_spec_id(generation="T0", kind="api_step_test", inputs=a.inputs, steps=a.steps, assertions=a.assertions)
    assert GeneratedTestSpec.from_dict(a.to_dict()).spec_id == a.spec_id


@pytest.mark.parametrize("bad", [
    {"schema_version": "0.0.1"},
    {"steps": [{"id": "step_1", "action": "shell", "path": "/x"}]},
    {"steps": [{"id": "step_1", "action": "http_request", "method": "GET", "path": "http://evil.test"}]},
    {"steps": [{"id": "step_1", "action": "http_request", "method": "GET", "path": "/api/health",
                "headers": {"x-evil": "1"}}]},
    {"steps": [{"id": "step_1", "action": "http_request", "method": "GET", "path": "/api/health",
                "assertions": [{"type": "eval", "op": "eq", "expected": True}]}]},
])
def test_closed_vocabulary_and_schema_rejects_unsafe_specs(bad):
    payload = _spec(**bad)
    with pytest.raises(SpecValidationError):
        GeneratedTestSpec.from_dict(payload)


def test_strategies_are_deterministic_and_stable_across_three_runs():
    analysis = _analysis(BASE)
    kwargs = {"adapter_id": "mern", "contract_version": adapters.ADAPTER_CONTRACT_VERSION, "profile_id": "prf_test"}
    runs = [[s.to_dict() for s in generate_specs(analysis, BASE, **kwargs)] for _ in range(3)]
    assert runs[0] == runs[1] == runs[2]
    assert len(runs[0]) >= 12
    assert {s["generation"] for s in runs[0]} >= {"T0", "T1", "T2"}
    assert sum(1 for s in runs[0] if s["kind"] == "api_step_test") >= 12
    assert sum(1 for s in runs[0] if s["kind"] == "browser_step_test") >= 3
    gate = stability_gate(analysis, BASE, repeats=3, **kwargs)
    assert gate["stable"] is True
    assert gate["repeats"] == 3


def test_validator_rejects_duplicate_ids_and_unsupported_adapter(tmp_path, monkeypatch):
    monkeypatch.setenv("ATA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATA_ALLOWED_PROJECT_ROOTS", str(BASE))
    settings = load_settings()
    repo = ProjectRepository(settings.db_path)
    project = repo.create(name="demo", root_path=str(BASE), adapter_id="mern", config={})
    analysis = _analysis(BASE)

    ok, reasons = adapter_validation(project, {**analysis, "supported": False})
    assert not ok and reasons

    spec = GeneratedTestSpec.create(**_spec())
    valid, rejected, report = validate_generated_specs([spec], project=project, analysis=analysis)
    assert len(valid) == 1 and not rejected and report["contract_version"] == adapters.ADAPTER_CONTRACT_VERSION
    valid, rejected, _ = validate_generated_specs([spec, spec], project=project, analysis=analysis)
    assert len(valid) == 1 and len(rejected) == 1
    assert any("duplicate" in r.lower() for r in rejected[0].validation_reasons)
