"""Filesystem path validation for project connection.

Never allow paths outside configured allowed roots.
"""

from __future__ import annotations

from pathlib import Path

from ata.core.config import get_settings


class PathPolicyError(ValueError):
    pass


def _resolve(path: Path) -> Path:
    # resolve() follows symlinks and normalizes .. segments.
    return path.expanduser().resolve(strict=False)


def allowed_roots() -> list[Path]:
    settings = get_settings()
    roots: list[Path] = []
    for raw in settings.allowed_project_roots:
        p = _resolve(Path(raw))
        roots.append(p)
    return roots


def validate_project_root(raw_path: str) -> Path:
    if not raw_path or not raw_path.strip():
        raise PathPolicyError("root_path is required")
    candidate = _resolve(Path(raw_path))
    roots = allowed_roots()
    if not any(candidate.is_relative_to(root) for root in roots):
        raise PathPolicyError("Project path is outside allowed roots")
    if not candidate.exists():
        raise PathPolicyError("Project path does not exist")
    if not candidate.is_dir():
        raise PathPolicyError("Project path must be a directory")
    # Re-resolve after existence check to collapse symlinks for existing path.
    real = candidate.resolve(strict=True)
    if not any(real.is_relative_to(root.resolve(strict=True) if root.exists() else root) for root in roots):
        raise PathPolicyError("Project path resolves outside allowed roots")
    return real


def ensure_within_root(root: Path, target: Path) -> Path:
    real_root = root.resolve(strict=True)
    real_target = target.resolve(strict=True)
    if not real_target.is_relative_to(real_root):
        raise PathPolicyError("Path escapes project root")
    return real_target
