from __future__ import annotations

import shlex
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ata.core.logging.redaction import redact_multiline
from ata.execution.recommendations import recommend_tests
from ata.localization.service import LocalizationService, read_source_snippet
from ata.projects.repository import ProjectRepository

from ..redaction import redact_response

router = APIRouter(prefix="/api/executions", tags=["executions"])

_SAFE_ID = r"^[A-Za-z0-9_:-]+(\.[A-Za-z0-9_:-]+)*$"
_SAFE_ABS = {"/opt/ata/venv/bin/python", "/opt/ata/node/bin/node"}
_DEFAULT_BASE_URL = "http://127.0.0.1:18080"
_BINARY_ARTIFACT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".zip"}


class InlineTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128, pattern=_SAFE_ID)
    test_id: str | None = Field(default=None, max_length=128, pattern=_SAFE_ID)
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
    base_url: str | None = Field(default=None, max_length=200)
    server: dict[str, Any] | None = None
    timeout_s: int | None = Field(default=None, ge=5, le=1800)


def _orch(request: Request):
    return request.app.state.execution_orchestrator


def _repo(request: Request) -> ProjectRepository:
    settings = request.app.state.settings
    return ProjectRepository(settings.db_path)


def _blocked_ports(request: Request) -> set[int]:
    return set(getattr(request.app.state.settings, "blocked_ports", set()))


def _check_command_tokens(cmd: Any, label: str) -> None:
    if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd)):
        raise HTTPException(status_code=400, detail=f"{label} must be a non-empty list of strings")
    if any(tok.startswith(("..", "~")) or (tok.startswith("/") and tok not in _SAFE_ABS) for tok in cmd):
        raise HTTPException(status_code=400, detail=f"{label} contains unsafe token")


def _check_server(server: Any, blocked_ports: set[int]) -> None:
    if server is None:
        return
    if not isinstance(server, dict):
        raise HTTPException(status_code=400, detail="server must be an object")
    _check_command_tokens(server.get("command"), "server.command")
    port = server.get("port", 18080)
    if not isinstance(port, int) or not (1 <= port <= 65535) or port in blocked_ports:
        raise HTTPException(status_code=400, detail="server.port is invalid or blocked")


def _with_snippets(localization: dict[str, Any], request: Request) -> dict[str, Any]:
    """Attach read-only redacted source snippets for ranked suspects."""
    if not localization:
        return localization
    orch = _orch(request)
    execution_id = localization.get("execution_id")
    project_root = None
    from ata.core.db import db_session
    with db_session(orch.db_path) as conn:
        row = conn.execute(
            "SELECT p.root_path FROM executions e LEFT JOIN projects p ON p.id=e.project_id WHERE e.id=?",
            (execution_id,),
        ).fetchone()
        if row:
            project_root = row["root_path"]
    suspects = []
    for s in localization.get("suspects", []):
        item = dict(s)
        if project_root and item.get("file_path"):
            item["snippet"] = read_source_snippet(project_root, item["file_path"], item.get("line_start"), item.get("line_end"))
        else:
            item["snippet"] = None
        suspects.append(item)
    out = dict(localization)
    out["suspects"] = suspects
    return out


def _check_base_url(base_url: str, blocked_ports: set[int]) -> tuple[str, int]:
    try:
        parts = urlsplit(base_url)
        port = parts.port
    except ValueError as e:
        raise HTTPException(status_code=400, detail="invalid base_url") from e
    if (
        parts.scheme != "http"
        or parts.hostname not in {"127.0.0.1", "localhost"}
        or port is None
        or port in blocked_ports
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise HTTPException(status_code=400, detail="base_url must be a loopback http URL with a non-blocked port and no credentials/query")
    return f"http://{parts.hostname}:{port}", port


def _validate_test(t: dict[str, Any], blocked_ports: set[int]) -> None:
    if t["kind"] == "project_test":
        _check_command_tokens(t.get("command"), "project_test command")
    elif t["kind"] == "browser_flow":
        url = (t.get("target") or {}).get("url")
        if not isinstance(url, str) or not url.startswith(("http://127.0.0.1:", "http://localhost:", "file://")):
            raise HTTPException(status_code=400, detail="browser_flow requires loopback/file URL")
        if url.startswith("http"):
            _check_base_url(url, blocked_ports)
    elif t["kind"] == "api_probe":
        port = t.get("base_port")
        if not isinstance(port, int) or not (1 <= port <= 65535) or port in blocked_ports:
            raise HTTPException(status_code=400, detail="api_probe requires a valid non-blocked base_port")
        path = (t.get("target") or {}).get("path") or "/"
        if not isinstance(path, str) or not path.startswith("/") or ".." in path.split("/") or "\\" in path:
            raise HTTPException(status_code=400, detail="api_probe target.path must be a clean absolute path")
    elif t["kind"] == "generated_spec":
        from ata.generation.spec import GeneratedTestSpec, SpecValidationError

        spec = (t.get("target") or {}).get("spec")
        try:
            if not isinstance(spec, dict):
                raise SpecValidationError("missing spec")
            GeneratedTestSpec.from_dict(spec)
        except (SpecValidationError, TypeError, ValueError, AttributeError) as e:
            raise HTTPException(status_code=400, detail=f"invalid generated spec: {e}") from e
        port = t.get("base_port")
        if not isinstance(port, int) or not (1 <= port <= 65535) or port in blocked_ports:
            raise HTTPException(status_code=400, detail="generated_spec requires a valid non-blocked base_port")
    else:
        raise HTTPException(status_code=400, detail="unsupported inline test kind")
    _check_server(t.get("server"), blocked_ports)


def _recommended_tests(
    recs: list[dict[str, Any]],
    analysis: dict[str, Any],
    *,
    base_url: str,
    port: int,
    server: dict[str, Any] | None,
    blocked_ports: set[int],
    timeout_s: int,
) -> list[dict[str, Any]]:
    test_script = ((analysis.get("profile") or {}).get("scripts") or {}).get("test")
    project_command: list[str] | None = None
    if isinstance(test_script, str) and test_script.strip():
        try:
            parsed = shlex.split(test_script)
            _check_command_tokens(parsed, "project_test command")
            project_command = parsed
        except (HTTPException, ValueError):
            project_command = None

    tests: list[dict[str, Any]] = []
    for rec in recs:
        t: dict[str, Any] = {
            "id": rec["id"],
            "test_id": rec["test_id"],
            "kind": rec["kind"],
            "name": rec["name"],
            "target": dict(rec.get("target") or {}),
            "timeout_s": min(timeout_s, 120),
        }
        target = t["target"]
        if rec["kind"] == "project_test":
            t["command"] = project_command
        elif rec["kind"] == "browser_flow":
            path = str(target.get("path") or "/")
            t["target"] = {**target, "url": f"{base_url}{path}"}
            t["server"] = server
        elif rec["kind"] == "api_probe":
            t["base_port"] = port
            t["server"] = server
        else:
            continue
        try:
            _validate_test(t, blocked_ports)
        except HTTPException:
            continue
        tests.append(t)
    return tests


@router.get("")
async def list_executions(request: Request, project_id: str | None = None, limit: int = 100) -> dict[str, Any]:
    return redact_response({"items": _orch(request).list(project_id=project_id, limit=limit)}, request)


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

    settings = request.app.state.settings
    if len(body.inline_tests) > settings.max_inline_tests:
        raise HTTPException(status_code=400, detail="too many inline tests for configured runner limit")
    timeout_s = body.timeout_s if body.timeout_s is not None else settings.default_execution_timeout_s
    if timeout_s > settings.max_execution_timeout_s:
        raise HTTPException(status_code=400, detail="timeout_s exceeds configured runner limit")
    for it in body.inline_tests:
        if it.timeout_s > min(settings.max_test_timeout_s, settings.max_execution_timeout_s):
            raise HTTPException(status_code=400, detail="inline test timeout_s exceeds configured runner limit")
    blocked_ports = _blocked_ports(request)
    _check_server(body.server, blocked_ports)
    base_url, port = _check_base_url(body.base_url or _DEFAULT_BASE_URL, blocked_ports)
    analysis = _public_analysis(latest)
    recs = recommend_tests(analysis)
    if body.test_ids:
        wanted = set(body.test_ids)
        recs = [r for r in recs if r["test_id"] in wanted or r["id"] in wanted]
        if not recs:
            raise HTTPException(status_code=400, detail="No matching recommended tests for provided test_ids")

    tests: list[dict[str, Any]] = []
    if body.inline_tests:
        for it in body.inline_tests:
            t = it.model_dump()
            t["test_id"] = t.get("test_id") or t["id"]
            _validate_test(t, blocked_ports)
            tests.append(t)
    else:
        tests = _recommended_tests(
            recs,
            analysis,
            base_url=base_url,
            port=port,
            server=body.server,
            blocked_ports=blocked_ports,
            timeout_s=timeout_s,
        )
    if not tests:
        raise HTTPException(status_code=400, detail="No executable tests selected")
    try:
        execution = _orch(request).start(project_id=body.project_id, tests=tests, trigger="manual", timeout_s=timeout_s)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="Project not found") from e
    return redact_response({"execution": execution}, request)


@router.get("/{execution_id}")
async def get_execution(execution_id: str, request: Request) -> dict[str, Any]:
    execution = _orch(request).get(execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return redact_response({"execution": execution}, request)


@router.post("/{execution_id}/cancel")
async def cancel_execution(execution_id: str, request: Request) -> dict[str, Any]:
    execution = _orch(request).cancel(execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    return redact_response({"execution": execution}, request)


@router.get("/{execution_id}/evidence")
async def list_evidence(execution_id: str, request: Request, source: str | None = None, severity: str | None = None, limit: int = 500) -> dict[str, Any]:
    if _orch(request).get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    items = _orch(request).evidence.list_for_execution(execution_id, source=source, severity=severity, limit=limit)
    return redact_response({"items": items}, request)


@router.get("/{execution_id}/errors")
async def list_execution_errors(execution_id: str, request: Request, limit: int = 200, include_correlation: bool = False) -> dict[str, Any]:
    orch = _orch(request)
    if orch.get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    items = orch.evidence.list_errors(execution_id=execution_id, limit=limit)
    if include_correlation:
        corr = LocalizationService(orch.db_path).list_correlations_for_evidence(execution_id)
        for item in items:
            item["correlations"] = corr.get(item["id"], [])
    return redact_response({"items": items}, request)


@router.post("/{execution_id}/localization")
async def compute_localization(execution_id: str, request: Request, force: bool = True) -> dict[str, Any]:
    orch = _orch(request)
    if orch.get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    svc = LocalizationService(orch.db_path)
    try:
        result = svc.compute_for_execution(execution_id, force=force)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="Execution not found") from e
    return redact_response({"localization": _with_snippets(result, request)}, request)


@router.get("/{execution_id}/localization")
async def get_localization(execution_id: str, request: Request) -> dict[str, Any]:
    orch = _orch(request)
    execution = orch.get(execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    svc = LocalizationService(orch.db_path)
    result = svc.get_for_execution(execution_id)
    if result is None:
        result = svc.compute_for_execution(execution_id, force=False)
    return redact_response({"localization": _with_snippets(result, request)}, request)


@router.get("/{execution_id}/correlations")
async def get_correlations(execution_id: str, request: Request) -> dict[str, Any]:
    orch = _orch(request)
    if orch.get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    result = LocalizationService(orch.db_path).get_for_execution(execution_id)
    return redact_response({"items": (result or {}).get("correlations", [])}, request)


@router.get("/{execution_id}/artifacts/{artifact_path:path}")
async def get_artifact(execution_id: str, artifact_path: str, request: Request) -> Response:
    orch = _orch(request)
    if orch.get(execution_id) is None:
        raise HTTPException(status_code=404, detail="Execution not found")
    resolved = orch.evidence.resolve_artifact(execution_id, artifact_path)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    if resolved.is_symlink() or resolved.stat().st_size > 2_000_000:
        raise HTTPException(status_code=400, detail="Artifact is unavailable or too large")
    suffix = resolved.suffix.lower()
    extras = tuple(getattr(request.app.state.settings, "redaction_extra_keys", ()))
    if suffix not in _BINARY_ARTIFACT_SUFFIXES:
        return Response(content=redact_multiline(resolved.read_text(encoding="utf-8", errors="replace"), extras), media_type="text/plain; charset=utf-8")
    media_type = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif", "zip": "application/zip"}[suffix.lstrip(".")]
    return Response(content=resolved.read_bytes(), media_type=media_type)
