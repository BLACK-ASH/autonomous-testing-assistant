from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ata.execution.recommendations import recommend_tests
from ata.projects.repository import ProjectRepository

router = APIRouter(prefix="/api/executions", tags=["executions"])


class InlineTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    test_id: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    kind: str = Field(min_length=1, max_length=32, pattern=r"^[a-z_]+$")
    name: str = Field(default="", max_length=200)
    target: dict[str, Any] = Field(default_factory=dict)
    command: list[str] | None = None
    server: dict[str, Any] | None = None
    base_port: int | None = Field(default=None, ge=1, le=65535)
    timeout_s: int = Field(default=60, ge=1, le=300)
    wait_ms: int = Field(default=300, ge=0, le=5000)


class ExecutionStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1, max_length=128)
    test_ids: list[str] = Field(default_factory=list, max_length=50)
    inline_tests: list[InlineTest] = Field(default_factory=list, max_length=20)
    timeout_s: int = Field(default=120, ge=5, le=600)


def _orch(request: Request):
    return request.app.state.execution_orchestrator


def _repo(request: Request) -> ProjectRepository:
    settings = request.app.state.settings
    return ProjectRepository(settings.db_path)


@router.get("")
async def list_executions(request: Request, project_id: str | None = None, limit: int = 100) -> dict[str, Any]:
    return {"items": _orch(request).list(project_id=project_id, limit=limit)}


@router.post("")
async def start_execution(body: ExecutionStart, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    project = repo.get(body.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(body.project_id)
    if latest is None:
        raise HTTPException(status_code=400, detail="Project must be analyzed before execution")
    from ata.api.routes.projects import _public_analysis

    analysis = _public_analysis(latest)
    recs = recommend_tests(analysis)
    selected = recs
    if body.test_ids:
        wanted = set(body.test_ids)
        selected = [r for r in recs if r["test_id"] in wanted or r["id"] in wanted]
        if not selected:
            raise HTTPException(status_code=400, detail="No matching recommended tests for provided test_ids")
    # Minimal executable config per kind; browser/api require a base_url or local server config supplied by caller in future.
    # For Phase 2 we execute project_test recommendations and allow api/browser only when target includes an explicit url.
    tests: list[dict[str, Any]] = []
    if body.inline_tests:
        for it in body.inline_tests:
            t = it.model_dump()
            t["test_id"] = t.get("test_id") or t["id"]
            # Only allow safe loopback/file targets and relative/cwd-contained commands.
            if t["kind"] == "project_test":
                cmd = t.get("command")
                if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd)):
                    raise HTTPException(status_code=400, detail="project_test inline test requires command list")
                safe_abs = {"/opt/ata/venv/bin/python", "/opt/ata/node/bin/node"}
                if any(tok.startswith(("..", "~")) or (tok.startswith("/") and tok not in safe_abs) for tok in cmd):
                    raise HTTPException(status_code=400, detail="project_test command must not contain absolute/parent paths outside sandbox tools")
            elif t["kind"] == "browser_flow":
                url = ((t.get("target") or {}).get("url"))
                if not isinstance(url, str) or not url.startswith(("http://127.0.0.1:", "http://localhost:", "file://")):
                    raise HTTPException(status_code=400, detail="browser_flow requires loopback/file URL")
            elif t["kind"] == "api_probe":
                port = t.get("base_port")
                if not isinstance(port, int):
                    raise HTTPException(status_code=400, detail="api_probe requires base_port")
                path = ((t.get("target") or {}).get("path") or "/")
                if not isinstance(path, str) or not path.startswith("/") or ".." in path.split("/") or "\\" in path:
                    raise HTTPException(status_code=400, detail="api_probe target.path must be a clean absolute path")
            else:
                raise HTTPException(status_code=400, detail="unsupported inline test kind")
            server = t.get("server")
            if server is not None:
                cmd = server.get("command")
                if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd)):
                    raise HTTPException(status_code=400, detail="server.command must be a list")
                if any(tok.startswith(("..", "~")) or (tok.startswith("/") and tok not in {"/opt/ata/venv/bin/python", "/opt/ata/node/bin/node"}) for tok in cmd):
                    raise HTTPException(status_code=400, detail="server.command contains unsafe token")
                port = server.get("port", 18080)
                if not isinstance(port, int) or not (1 <= port <= 65535):
                    raise HTTPException(status_code=400, detail="server.port must be in 1..65535")
            tests.append(t)
    else:
        for rec in selected:
            t = {
                "id": rec["id"],
                "test_id": rec["test_id"],
                "kind": rec["kind"],
                "name": rec["name"],
                "target": rec.get("target", {}),
                "timeout_s": min(body.timeout_s, 120),
            }
            if rec["kind"] == "project_test":
                cmd = (analysis.get("profile") or {}).get("detected_commands", {}).get("test")
                if not cmd:
                    t["command"] = None
                else:
                    # only allow simple command strings; never shell
                    t["command"] = cmd if isinstance(cmd, list) else __import__("shlex").split(str(cmd))
            elif rec["kind"] == "browser_flow":
                url = rec.get("target", {}).get("url")
                if not isinstance(url, str) or not url.startswith(("http://127.0.0.1", "http://localhost", "file://")):
                    continue
                t["target"] = {**rec.get("target", {}), "url": url}
            elif rec["kind"] == "api_probe":
                base = rec.get("target", {}).get("base_url")
                if not isinstance(base, str):
                    continue
                t["target"] = rec.get("target", {})
            tests.append(t)
    if not tests:
        raise HTTPException(status_code=400, detail="No executable tests selected (project tests need detected command; browser/api need explicit loopback URL)")
    try:
        execution = _orch(request).start(project_id=body.project_id, tests=tests, trigger="manual", timeout_s=body.timeout_s)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="Project not found") from e
    return {"execution": execution}


@router.get("/{execution_id}")
async def get_execution(execution_id: str, request: Request) -> dict[str, Any]:
    execution = _orch(request).get(execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return {"execution": execution}


@router.post("/{execution_id}/cancel")
async def cancel_execution(execution_id: str, request: Request) -> dict[str, Any]:
    execution = _orch(request).cancel(execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return {"execution": execution}


@router.get("/{execution_id}/evidence")
async def list_evidence(execution_id: str, request: Request, source: str | None = None, severity: str | None = None, limit: int = 500) -> dict[str, Any]:
    if _orch(request).get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    items = _orch(request).evidence.list_for_execution(execution_id, source=source, severity=severity, limit=limit)
    return {"items": items}


@router.get("/{execution_id}/errors")
async def list_execution_errors(execution_id: str, request: Request, limit: int = 200) -> dict[str, Any]:
    if _orch(request).get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return {"items": _orch(request).evidence.list_errors(execution_id=execution_id, limit=limit)}
