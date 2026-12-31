"""Adapter-aware validation plus oracle, duplicate and stability gates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ata.generation.spec import (
    GENERATED_SPEC_VERSION,
    GeneratedTestSpec,
    SpecValidationError,
    canonical_json,
)
from ata.generation.strategies import generate_specs
from ata.projects import adapters
from ata.projects.paths import validate_project_root

REQUIRED_CAPABILITIES = frozenset({"discover_surfaces", "discover_tests"})


def adapter_validation(project: Any, analysis: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    adapter_id = str(project.adapter_id or "none")
    caps = adapters.capabilities_for(adapter_id)
    registry = adapters.get_registry()
    manifest = next((m for m in registry.manifests() if m.adapter_id == adapter_id), None)
    manifest_version = getattr(manifest, "contract_version", None)
    if adapter_id == "none" or not caps:
        reasons.append("unsupported project: no adapter capabilities")
    missing = sorted(REQUIRED_CAPABILITIES - set(caps))
    if missing:
        reasons.append("adapter lacks required capabilities: " + ", ".join(missing))
    if manifest_version and manifest_version != adapters.ADAPTER_CONTRACT_VERSION:
        reasons.append("adapter contract version mismatch")
    if analysis.get("supported") is False:
        reasons.append("analysis snapshot is unsupported")
    return (not reasons), reasons


def oracle_gate(spec: GeneratedTestSpec) -> tuple[bool, list[str]]:
    """Reject ambiguous, empty, unsupported or non-deterministic oracles."""
    reasons: list[str] = []
    oracle = spec.oracle()
    assertions = oracle["assertions"]
    if not assertions:
        reasons.append("oracle has no assertions")
    for a in assertions:
        kind = a.get("type")
        if kind == "status_code" and a.get("op") != "eq":
            reasons.append("status_code oracle must be exact")
        if kind in {"json_path", "text_contains"} and a.get("expected") in (None, ""):
            reasons.append(f"{kind} oracle expectation is empty/ambiguous")
    if spec.kind == "api_step_test" and not any(s["action"] == "http_request" for s in oracle["steps"]):
        reasons.append("API spec has no HTTP step")
    if spec.kind == "browser_step_test" and not any(s["action"] == "browser_open" for s in oracle["steps"]):
        reasons.append("browser spec has no browser_open step")
    return (not reasons), reasons


def validate_generated_specs(
    specs: list[GeneratedTestSpec],
    *,
    project: Any,
    analysis: dict[str, Any],
) -> tuple[list[GeneratedTestSpec], list[GeneratedTestSpec], dict[str, Any]]:
    """Return (valid, rejected, adapter_report)."""
    adapter_ok, adapter_reasons = adapter_validation(project, analysis)
    valid: list[GeneratedTestSpec] = []
    rejected: list[GeneratedTestSpec] = []
    seen_ids: set[str] = set()
    seen_fingerprints: dict[str, str] = {}
    for spec in specs:
        reasons = list(adapter_reasons)
        if spec.schema_version != GENERATED_SPEC_VERSION:
            reasons.append("unsupported schema_version")
        try:
            GeneratedTestSpec.from_dict(spec.to_dict())
        except SpecValidationError as e:
            reasons.append(f"closed vocabulary violation: {e}")
        _ok, oracle_reasons = oracle_gate(spec)
        reasons.extend(oracle_reasons)
        if spec.spec_id in seen_ids:
            reasons.append("duplicate spec_id")
        seen_ids.add(spec.spec_id)
        fingerprint = canonical_json({"inputs": spec.inputs, "steps": spec.steps, "assertions": spec.assertions})
        if fingerprint in seen_fingerprints:
            reasons.append(f"duplicate content of {seen_fingerprints[fingerprint]}")
        else:
            seen_fingerprints[fingerprint] = spec.spec_id
        spec.validation_reasons = reasons
        if reasons:
            spec.validation_status = "rejected"
            rejected.append(spec)
        else:
            spec.validation_status = "validated"
            valid.append(spec)
    return valid, rejected, {"ok": adapter_ok, "reasons": adapter_reasons, "contract_version": adapters.ADAPTER_CONTRACT_VERSION}


def stability_gate(
    analysis: dict[str, Any],
    root: Path,
    *,
    adapter_id: str,
    contract_version: str,
    profile_id: str | None = None,
    repeats: int = 3,
) -> dict[str, Any]:
    """Repeat generation and require byte-identical spec IDs and content."""
    if repeats < 2:
        raise ValueError("stability gate requires at least 2 repeats")
    runs: list[list[dict[str, Any]]] = []
    for _ in range(repeats):
        generated = generate_specs(
            analysis, root,
            adapter_id=adapter_id, contract_version=contract_version, profile_id=profile_id,
        )
        runs.append([
            {
                "spec_id": s.spec_id,
                "generation": s.generation,
                "kind": s.kind,
                "fingerprint": canonical_json({"inputs": s.inputs, "steps": s.steps, "assertions": s.assertions}),
            }
            for s in generated
        ])
    baseline = runs[0]
    stable = all(run == baseline for run in runs[1:])
    return {
        "stable": stable,
        "repeats": repeats,
        "spec_count": len(baseline),
        "digest": canonical_json([r["spec_id"] for r in baseline]),
        "ids": [r["spec_id"] for r in baseline],
        "reasons": [] if stable else ["generated spec IDs or content changed across repeated runs"],
    }


def validated_project_root(project: Any) -> Path:
    return validate_project_root(project.root_path)
