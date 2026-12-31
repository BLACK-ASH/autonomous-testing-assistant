from __future__ import annotations

import socket
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ata.generation.repository import GeneratedTestRepository
from ata.generation.spec import GeneratedTestSpec, SpecValidationError
from ata.generation.strategies import generate_specs
from ata.generation.validation import (
    adapter_validation,
    stability_gate,
    validate_generated_specs,
    validated_project_root,
)
from ata.projects import adapters
from ata.projects.repository import ProjectRepository

from ..redaction import redact_response

router = APIRouter(prefix="/api/test-suite", tags=["test-suite"])

NODE_BIN = "/opt/ata/node/bin/node"
TERMINAL = frozenset({"passed", "failed", "canceled", "cancelled", "timeout", "blocked", "error"})


class ProjectBody(BaseModel):
    project_id: str = Field(min_length=1, max_length=128)


class SpecSelectionBody(BaseModel):
    project_id: str = Field(min_length=1, max_length=128)
    spec_ids: list[str] | None = Field(default=None, max_length=100)


def _context(request: Request, project_id: str) -> tuple[Any, dict[str, Any], Path, GeneratedTestRepository]:
    settings = request.app.state.settings
    repo = ProjectRepository(settings.db_path)
    project = repo.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(project_id)
    if latest is None:
        raise HTTPException(status_code=400, detail="Project must be analyzed before test suite generation")
    from .projects import _public_analysis

    root = validated_project_root(project)
    return project, _public_analysis(latest), root, GeneratedTestRepository(settings.db_path)


def _free_port(blocked: set[int]) -> int:
    for _ in range(20):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in blocked:
            return port
    raise HTTPException(status_code=503, detail="No free loopback port for generated test suite")


def _server(request: Request, analysis: dict[str, Any]) -> dict[str, Any]:
    port = _free_port(set(getattr(request.app.state.settings, "blocked_ports", set())))
    cmd = [NODE_BIN, "server/app.js"]
    start = ((analysis.get("profile") or {}).get("scripts") or {}).get("start")
    if isinstance(start, str):
        parts = start.split()
        if len(parts) == 2 and parts[0] == "node" and not parts[1].startswith(("/", "..")):
            cmd = [NODE_BIN, parts[1]]
    else:
        manifest = next((m for m in adapters.get_registry().manifests() if m.adapter_id == analysis.get("adapter_id")), None)
        if manifest and manifest.start_command:
            cmd = list(manifest.start_command)
    return {"command": cmd, "port": port, "ready_timeout_s": 15}


def _compile(row: dict[str, Any], server: dict[str, Any], port: int) -> dict[str, Any]:
    return {
        "id": f"gen_{row['spec_id']}",
        "test_id": row["spec_id"],
        "kind": "generated_spec",
        "name": str((row["spec"].get("provenance") or {}).get("name") or row["spec_id"]),
        "target": {"spec": row["spec"]},
        "base_port": port,
        "server": server,
        "timeout_s": 30,
    }


def _execute_tests(request: Request, project_id: str, tests: list[dict[str, Any]], *, trigger: str, status_map: dict[str, tuple[str, list[str]]] | None = None) -> dict[str, Any]:
    """Execute compiled tests in bounded chunks and wait for terminal results."""
    orch = request.app.state.execution_orchestrator
    settings = request.app.state.settings
    chunk_size = max(1, int(settings.max_inline_tests))
    execution_ids: list[str] = []
    results: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(60, int(settings.max_execution_timeout_s))
    for i in range(0, len(tests), chunk_size):
        batch = tests[i:i + chunk_size]
        try:
            execution = orch.start(project_id=project_id, tests=batch, trigger=trigger, timeout_s=min(300, int(settings.max_execution_timeout_s)))
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"generated test execution blocked: {e}") from e
        eid = execution["id"]
        execution_ids.append(eid)
        while time.monotonic() < deadline:
            row = orch.get(eid)
            if row and row.get("status") in TERMINAL:
                break
            time.sleep(0.2)
        row = orch.get(eid) or {}
        if row.get("status") not in TERMINAL:
            raise HTTPException(status_code=504, detail=f"generated test execution timed out: {eid}")
        batch_results = (row.get("summary") or {}).get("results") or []
        for r in batch_results:
            results.append(r)
            if status_map is not None and r.get("test_id"):
                if r.get("status") == "passed":
                    status_map[str(r["test_id"])] = ("promoted", [])
                else:
                    status_map[str(r["test_id"])] = ("rejected", [f"failed clean-harness oracle: {r.get('status')}"])
    return {
        "execution_ids": execution_ids,
        "tests_total": len(results),
        "tests_passed": sum(1 for r in results if r.get("status") == "passed"),
        "tests_failed": sum(1 for r in results if r.get("status") != "passed"),
        "results": results,
    }


@router.post("/generate")
async def generate(body: ProjectBody, request: Request) -> dict[str, Any]:
    project, analysis, root, gen_repo = _context(request, body.project_id)
    adapter_id = str(project.adapter_id or "none")
    ok, reasons = adapter_validation(project, analysis)
    if not ok:
        raise HTTPException(status_code=400, detail={"message": "adapter validation failed", "reasons": reasons})
    contract = adapters.ADAPTER_CONTRACT_VERSION
    stability = stability_gate(analysis, root, adapter_id=adapter_id, contract_version=contract, profile_id=analysis.get("profile_id"))
    if not stability["stable"]:
        raise HTTPException(status_code=422, detail={"message": "stability gate failed", "stability": stability})
    specs = generate_specs(analysis, root, adapter_id=adapter_id, contract_version=contract, profile_id=analysis.get("profile_id"))
    valid, rejected, adapter_report = validate_generated_specs(specs, project=project, analysis=analysis)
    gen_repo.replace_specs(body.project_id, analysis.get("profile_id"), valid + rejected)
    summary = {
        "generated": len(specs),
        "valid": len(valid),
        "rejected": len(rejected),
        "adapter": adapter_report,
        "stability": stability,
    }
    gen_repo.record_run(project_id=body.project_id, execution_id=None, action="generate", summary=summary)
    return redact_response({**summary, "specs": gen_repo.list(body.project_id)}, request)


@router.get("/specs")
async def list_specs(request: Request, project_id: str | None = None, status: str | None = None, generation: str | None = None) -> dict[str, Any]:
    gen_repo = GeneratedTestRepository(request.app.state.settings.db_path)
    return redact_response({"items": gen_repo.list(project_id, status=status, generation=generation)}, request)


@router.get("/specs/{spec_id}")
async def get_spec(spec_id: str, request: Request) -> dict[str, Any]:
    gen_repo = GeneratedTestRepository(request.app.state.settings.db_path)
    row = gen_repo.get(spec_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Generated spec not found")
    return redact_response({"spec": row}, request)


@router.post("/validate")
async def validate(body: ProjectBody, request: Request) -> dict[str, Any]:
    project, analysis, root, gen_repo = _context(request, body.project_id)
    stability = stability_gate(
        analysis, root,
        adapter_id=str(project.adapter_id or "none"),
        contract_version=adapters.ADAPTER_CONTRACT_VERSION,
        profile_id=analysis.get("profile_id"),
    )
    ok, adapter_reasons = adapter_validation(project, analysis)
    rows = gen_repo.list(body.project_id)
    statuses: dict[str, tuple[str, list[str]]] = {}
    for row in rows:
        reasons = list(adapter_reasons)
        if not stability["stable"]:
            reasons.extend(stability["reasons"])
        try:
            GeneratedTestSpec.from_dict(row["spec"])
        except SpecValidationError as e:
            reasons.append(f"closed vocabulary violation: {e}")
        statuses[row["spec_id"]] = ("rejected" if reasons else "validated", reasons)
    gen_repo.update_statuses(body.project_id, statuses)
    summary = {
        "adapter_ok": ok,
        "adapter_reasons": adapter_reasons,
        "stability": stability,
        "validated": sum(1 for s, _ in statuses.values() if s == "validated"),
        "rejected": sum(1 for s, _ in statuses.values() if s == "rejected"),
    }
    gen_repo.record_run(project_id=body.project_id, execution_id=None, action="validate", summary=summary)
    return redact_response({**summary, "specs": gen_repo.list(body.project_id)}, request)


@router.post("/promote")
async def promote(body: SpecSelectionBody, request: Request) -> dict[str, Any]:
    _, analysis, _, gen_repo = _context(request, body.project_id)
    candidates = gen_repo.list(body.project_id, status="validated")
    if body.spec_ids is not None:
        wanted = set(body.spec_ids)
        candidates = [c for c in candidates if c["spec_id"] in wanted]
    if not candidates:
        raise HTTPException(status_code=400, detail="No validated generated specs to promote")
    server = _server(request, analysis)
    port = server["port"]
    tests = [_compile(row, server, port) for row in candidates]
    statuses: dict[str, tuple[str, list[str]]] = {}
    # Pre-mark missing results as rejected so a partial crash can never promote them.
    for row in candidates:
        statuses[row["spec_id"]] = ("rejected", ["no clean-harness execution result"])
    outcome = _execute_tests(request, body.project_id, tests, trigger="test_suite_promote", status_map=statuses)
    gen_repo.update_statuses(body.project_id, statuses)
    promoted = sum(1 for s, _ in statuses.values() if s == "promoted")
    summary = {"promoted": promoted, "rejected": len(statuses) - promoted, **outcome}
    gen_repo.record_run(project_id=body.project_id, execution_id=outcome["execution_ids"][0] if outcome["execution_ids"] else None, action="promote", summary=summary)
    return redact_response({**summary, "specs": gen_repo.list(body.project_id)}, request)


@router.post("/execute")
async def execute(body: SpecSelectionBody, request: Request) -> dict[str, Any]:
    _, analysis, _, gen_repo = _context(request, body.project_id)
    promoted = gen_repo.list(body.project_id, status="promoted")
    if body.spec_ids is not None:
        wanted = set(body.spec_ids)
        promoted = [p for p in promoted if p["spec_id"] in wanted]
    if not promoted:
        raise HTTPException(status_code=400, detail="No promoted generated specs to execute")
    server = _server(request, analysis)
    port = server["port"]
    tests = [_compile(row, server, port) for row in promoted]
    outcome = _execute_tests(request, body.project_id, tests, trigger="test_suite_execute")
    gen_repo.record_run(project_id=body.project_id, execution_id=outcome["execution_ids"][0] if outcome["execution_ids"] else None, action="execute", summary=outcome)
    return redact_response(outcome, request)


@router.get("/runs")
async def list_runs(request: Request, project_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    gen_repo = GeneratedTestRepository(request.app.state.settings.db_path)
    return redact_response({"items": gen_repo.list_runs(project_id, limit=min(limit, 100))}, request)
