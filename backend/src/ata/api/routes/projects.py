from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ata.execution.recommendations import recommend_tests
from ata.projects import adapters
from ata.projects.paths import PathPolicyError, validate_project_root
from ata.projects.repository import ProjectRepository

router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    root_path: str = Field(min_length=1, max_length=2000)
    adapter_id: str | None = Field(default=None, pattern=r"^[a-z0-9_-]+$")


def _repo(request: Request) -> ProjectRepository:
    settings = request.app.state.settings
    return ProjectRepository(settings.db_path)


def _project_payload(p: Any) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "root_path": p.root_path,
        "adapter_id": p.adapter_id,
        "status": p.status,
        "config": p.config,
        "created_at": p.created_at,
        "updated_at": p.updated_at,
    }


@router.get("")
async def list_projects(request: Request) -> dict[str, Any]:
    repo = _repo(request)
    return {"items": [_project_payload(p) for p in repo.list()]}


@router.post("")
async def create_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
    try:
        root = validate_project_root(body.root_path)
    except PathPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    adapter_id = body.adapter_id or adapters.detect(root).adapter_id
    if not adapters.supports(adapter_id):
        raise HTTPException(status_code=400, detail=f"Unsupported adapter: {adapter_id}")

    name = (body.name or root.name).strip() or root.name
    config = {"env_key_names": [], "notes": "env values are never stored"}
    repo = _repo(request)
    # prevent duplicate root
    for existing in repo.list():
        if Path(existing.root_path).resolve() == root:
            raise HTTPException(status_code=409, detail="Project already connected")
    project = repo.create(name=name, root_path=str(root), adapter_id=adapter_id, config=config)
    return {"project": _project_payload(project)}


@router.get("/{project_id}")
async def get_project(project_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    project = repo.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(project_id)
    return {"project": _project_payload(project), "latest_analysis": _analysis_meta(latest)}


@router.delete("/{project_id}")
async def delete_project(project_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    if not repo.delete(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return {"ok": True}


@router.post("/{project_id}/analyze")
async def analyze_project(project_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    project = repo.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    try:
        result = adapters.analyze(project.root_path)
    except PathPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {type(e).__name__}") from e

    profile_id = repo.save_analysis(
        project_id=project.id,
        adapter_id=project.adapter_id,
        analysis=result,
    )
    latest = repo.latest_analysis(project_id)
    return {
        "project": _project_payload(repo.get(project_id)),
        "analysis": {
            "profile_id": profile_id,
            "summary": result["summary"],
            "profile": result["profile"],
            "source_files": result["source_files"],
            "symbols": result["symbols"],
            "surfaces": result["surfaces"],
            "test_cases": result["test_cases"],
        },
        "latest_analysis": _analysis_meta(latest),
    }


@router.get("/{project_id}/analysis/latest")
async def latest_analysis(project_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    project = repo.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(project_id)
    if latest is None:
        raise HTTPException(status_code=404, detail="No analysis found")
    # strip internal DB-only columns
    return {
        "project": _project_payload(project),
        "analysis": _public_analysis(latest),
    }


@router.get("/{project_id}/recommendations")
async def project_recommendations(project_id: str, request: Request) -> dict[str, Any]:
    """Rule-based recommendations from the latest analysis snapshot."""
    repo = _repo(request)
    if repo.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(project_id)
    if latest is None:
        raise HTTPException(status_code=404, detail="No analysis found")
    return {"profile_id": latest["profile_id"], "items": recommend_tests(_public_analysis(latest))}


def _analysis_meta(latest: dict[str, Any] | None) -> dict[str, Any] | None:
    if not latest:
        return None
    return {
        "profile_id": latest["profile_id"],
        "created_at": latest["created_at"],
        "summary": latest["summary"],
    }


def _public_analysis(latest: dict[str, Any]) -> dict[str, Any]:
    def clean(rows: list[dict[str, Any]], keep: list[str]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            item = {k: r.get(k) for k in keep}
            if "metadata" in keep:
                item["metadata"] = r.get("metadata", {})
            out.append(item)
        return out

    return {
        "profile_id": latest["profile_id"],
        "created_at": latest["created_at"],
        "summary": latest["summary"],
        "profile": latest["profile"],
        "source_files": clean(
            latest["source_files"],
            ["id", "rel_path", "language", "size_bytes", "sha256", "metadata"],
        ),
        "symbols": clean(
            latest["symbols"],
            ["id", "source_file_id", "kind", "name", "start_line", "end_line", "signature", "exported", "metadata"],
        ),
        "surfaces": clean(
            latest["surfaces"],
            ["id", "kind", "method", "path", "name", "source_file_id", "symbol_id", "metadata"],
        ),
        "test_cases": clean(
            latest["test_cases"],
            ["id", "source", "kind", "name", "rel_path", "framework", "status", "metadata"],
        ),
    }
