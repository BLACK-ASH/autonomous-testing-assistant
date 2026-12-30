"""Phase 6 regressions: runtime dependency declaration and deterministic latest analysis."""

from __future__ import annotations

import tomllib
from pathlib import Path

from ata.core.config.settings import Settings
from ata.core.db import db_session
from ata.projects.repository import ProjectRepository

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_httpx_is_runtime_dependency_not_dev_only():
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    runtime = data["project"]["dependencies"]
    dev = data["project"]["optional-dependencies"]["dev"]
    assert any(dep.startswith("httpx") for dep in runtime)
    assert not any(dep.startswith("httpx") for dep in dev)


def test_latest_analysis_breaks_created_at_ties_deterministically(tmp_path: Path):
    settings = Settings(data_dir=tmp_path)
    repo = ProjectRepository(settings.db_path)
    project = repo.create(
        name="sample", root_path=str(tmp_path / "project"), adapter_id="mern", config={}
    )
    with db_session(settings.db_path) as conn:
        for pid in ("prf_first", "prf_second"):
            conn.execute(
                "INSERT INTO project_profiles(id,project_id,adapter_id,created_at,profile_json,summary_json)"
                " VALUES (?,?,?,?,?,?)",
                (pid, project.id, "mern", "2026-01-01T00:00:00+00:00", '{"label":"' + pid + '"}', "{}"),
            )
    latest = repo.latest_analysis(project.id)
    assert latest is not None
    assert latest["profile_id"] == "prf_second"
