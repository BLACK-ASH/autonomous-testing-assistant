"""Built-in project capability surface (no plugin registry in Phase 6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import DetectionResult, ProjectAdapter, ProjectProfile
from .mern import MernAdapter

_BUILTIN_ADAPTER: ProjectAdapter = MernAdapter()


def detect(root: Path) -> DetectionResult:
    return _BUILTIN_ADAPTER.detect(root)


def profile(root: Path) -> ProjectProfile:
    return _BUILTIN_ADAPTER.profile(root)


def supports(adapter_id: str) -> bool:
    return adapter_id == _BUILTIN_ADAPTER.id


def analyze(root_path: str) -> dict[str, Any]:
    from ata.analysis.mern import analyze_mern_project

    return analyze_mern_project(root_path)
