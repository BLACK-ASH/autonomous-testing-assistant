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


def _project_payload(p: Any, *, detection: dict[str, Any] | None = None) -> dict[str, Any]:
    caps = adapters.capabilities_for(p.adapter_id)
    payload = {
        "id": p.id,
        "name": p.name,
        "root_path": p.root_path,
        "adapter_id": p.adapter_id,
        "status": p.status,
        "config": p.config,
        "capabilities": caps,
        "supported": bool(caps),
        "unsupported_reason": None if caps else "No supported adapter capabilities are available for this project.",
        "created_at": p.created_at,
        "updated_at": p.updated_at,
    }
    if detection is not None:
        payload["detection"] = detection
        payload["capabilities"] = detection.get("capabilities", caps)
        payload["supported"] = bool(detection.get("supported"))
        payload["unsupported_reason"] = detection.get("unsupported_reason")
    return payload


@router.get("")
async def list_projects(request: Request) -> dict[str, Any]:
    repo = _repo(request)
    items = []
    for p in repo.list():
        item = _project_payload(p)
        latest = repo.latest_analysis(p.id)
        if latest and isinstance(latest.get("profile"), dict):
            det = latest["profile"].get("detection")
            if isinstance(det, dict):
                item["detection"] = det
                item["capabilities"] = det.get("capabilities", item["capabilities"])
                item["supported"] = bool(det.get("supported"))
                item["unsupported_reason"] = det.get("unsupported_reason")
        items.append(item)
    return {"items": items}


@router.get("/adapters")
async def list_adapters() -> dict[str, Any]:
    return {"items": adapters.list_adapters(), "contract_version": adapters.ADAPTER_CONTRACT_VERSION}


@router.post("")
async def create_project(body: ProjectCreate, request: Request) -> dict[str, Any]:
    try:
        root = validate_project_root(body.root_path)
    except PathPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    detection = None
    if body.adapter_id:
        adapter_id = body.adapter_id
        if adapter_id == "none":
            detection = {
                "adapter_id": "none",
                "detected": False,
                "confidence": 0.0,
                "reasons": ["Adapter explicitly set to none."],
                "capabilities": [],
                "supported": False,
                "unsupported_reason": "No adapter selected; project recorded with capabilities=none.",
            }
        elif not adapters.supports(adapter_id):
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported adapter: {adapter_id}. Supported adapters: "
                + ", ".join(a["adapter_id"] for a in adapters.list_adapters() if a.get("supported")),
            )
    else:
        detected = adapters.detect(root)
        detection = {
            "adapter_id": detected.adapter_id,
            "detected": detected.detected,
            "confidence": detected.confidence,
            "reasons": detected.reasons,
            "capabilities": detected.capabilities,
            "supported": detected.supported,
            "unsupported_reason": detected.unsupported_reason,
        }
        adapter_id = detected.adapter_id

    name = (body.name or root.name).strip() or root.name
    config = {"env_key_names": [], "notes": "env values are never stored"}
    repo = _repo(request)
    # prevent duplicate root
    for existing in repo.list():
        if Path(existing.root_path).resolve() == root:
            raise HTTPException(status_code=409, detail="Project already connected")
    project = repo.create(name=name, root_path=str(root), adapter_id=adapter_id, config=config)
    if adapter_id == "none" or (detection and not detection.get("supported")):
        # mark unsupported without pretending analysis exists
        with _db(request) as conn:
            conn.execute("UPDATE projects SET status='unsupported', updated_at=updated_at WHERE id=?", (project.id,))
        project = repo.get(project.id) or project
    return {"project": _project_payload(project, detection=detection)}


def _db(request: Request):
    from ata.core.db import db_session

    return db_session(request.app.state.settings.db_path)


@router.get("/{project_id}")
async def get_project(project_id: str, request: Request) -> dict[str, Any]:
    repo = _repo(request)
    project = repo.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    latest = repo.latest_analysis(project_id)
    detection = (latest or {}).get("profile", {}).get("detection") if latest else None
    return {"project": _project_payload(project, detection=detection), "latest_analysis": _analysis_meta(latest)}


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
        result = adapters.analyze(project.root_path, adapter_id=project.adapter_id)
    except PathPolicyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except adapters.CapabilityNotSupportedError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Analysis failed: {type(e).__name__}") from e

    profile_id = repo.save_analysis(
        project_id=project.id,
        adapter_id=project.adapter_id,
        analysis=result,
    )
    # reflect unsupported status explicitly
    status = "analyzed" if result.get("supported") else "unsupported"
    with _db(request) as conn:
        conn.execute("UPDATE projects SET status=?, updated_at=datetime('now') WHERE id=?", (status, project.id))
        conn.execute(
            "UPDATE stale_surfaces SET resolved_at=datetime('now') WHERE project_id=? AND resolved_at IS NULL",
            (project.id,),
        )
    latest = repo.latest_analysis(project_id)
    return {
        "project": _project_payload(repo.get(project_id) or project, detection=(result.get("profile") or {}).get("detection")),
        "analysis": {
            "profile_id": profile_id,
            "summary": result["summary"],
            "profile": result["profile"],
            "source_files": result["source_files"],
            "symbols": result["symbols"],
            "surfaces": result["surfaces"],
            "test_cases": result["test_cases"],
            "capabilities": result.get("capabilities", []),
            "supported": result.get("supported", False),
            "unsupported_reason": result.get("unsupported_reason"),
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
        "project": _project_payload(project, detection=(latest.get("profile") or {}).get("detection")),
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
    public = _public_analysis(latest)
    if not public.get("supported", True):
        return {
            "profile_id": latest["profile_id"],
            "items": [],
            "capabilities": public.get("capabilities", []),
            "supported": False,
            "unsupported_reason": public.get("unsupported_reason"),
        }
    return {"profile_id": latest["profile_id"], "items": recommend_tests(public), "capabilities": public.get("capabilities", []), "supported": True}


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
        "capabilities": (latest.get("profile") or {}).get("capabilities", latest.get("summary", {}).get("capabilities", [])),
        "supported": (latest.get("profile") or {}).get("supported", latest.get("summary", {}).get("supported", True)),
        "unsupported_reason": (latest.get("profile") or {}).get("unsupported_reason"),
    }
