"""Compatibility shim: Phase 7 analysis is adapter-driven via registry."""

from __future__ import annotations

from typing import Any

from ata.projects.adapters import get_registry
from ata.projects.adapters.mern import MernAdapter

from .mern_analysis import analyze_project, discover_tests_for_root

__all__ = ["analyze_mern_project", "analyze_project", "discover_tests_for_root"]


def analyze_mern_project(root_path: str) -> dict[str, Any]:
    reg = get_registry()
    adapter = reg.get("mern") or MernAdapter()
    return analyze_project(root_path, adapter=adapter)
