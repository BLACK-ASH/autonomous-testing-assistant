"""Disposable execution workspace creation and original-project integrity helpers."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any

MAX_WORKSPACE_BYTES = 50_000_000
MAX_WORKSPACE_FILES = 5_000
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".next",
        ".venv",
        "venv",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ssh",
        ".aws",
        ".kube",
    }
)
_SECRET_NAME_PARTS = ("secret", "credential", "token", "private_key", "id_rsa", "id_ed25519")
_SECRET_EXACT = frozenset({".env", ".npmrc", ".netrc", ".git-credentials", ".gitconfig"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks")


def is_secret_name(name: str) -> bool:
    lower = name.lower()
    if lower in _SECRET_EXACT:
        return True
    if lower.startswith(".env.") or lower.endswith(_SECRET_SUFFIXES):
        return True
    return any(p in lower for p in _SECRET_NAME_PARTS)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_tree(root: Path, *, max_files: int = MAX_WORKSPACE_FILES, max_bytes: int = MAX_WORKSPACE_BYTES) -> dict[str, str]:
    """Hash all regular, non-secret files under root for integrity verification."""
    root = root.resolve()
    out: dict[str, str] = {}
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if d not in EXCLUDED_DIRS and not is_secret_name(d) and not (Path(dirpath) / d).is_symlink()
        ]
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_symlink() or not p.is_file() or is_secret_name(name):
                continue
            size = p.stat().st_size
            if size > max_bytes or total + size > max_bytes or len(out) >= max_files:
                raise ValueError("workspace integrity cap exceeded; cannot verify original project unchanged")
            rel = p.relative_to(root).as_posix()
            out[rel] = _sha256(p)
            total += size
    return out


def prepare_workspace(source_root: Path, dest_root: Path) -> dict[str, Any]:
    """Create a safe, isolated copy of source_root at dest_root. Never mutates source."""
    source = source_root.resolve()
    dest = dest_root.resolve()
    if not source.is_dir():
        raise ValueError("source root must be an existing directory")
    if source == dest or source in dest.parents or dest in source.parents:
        raise ValueError("workspace must not overlap source root")
    if dest.exists():
        raise ValueError("workspace destination already exists")
    dest.mkdir(parents=True)

    manifest: dict[str, str] = {}
    total = 0
    excluded = {"symlinks": 0, "secret_files": 0, "excluded_dirs": 0, "oversized_skipped": 0}
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        kept: list[str] = []
        for d in sorted(dirnames):
            full = Path(dirpath) / d
            if full.is_symlink():
                excluded["symlinks"] += 1
            elif d in EXCLUDED_DIRS or is_secret_name(d):
                excluded["excluded_dirs"] += 1
            else:
                kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if p.is_symlink():
                excluded["symlinks"] += 1
                continue
            if not p.is_file():
                continue
            if is_secret_name(name):
                excluded["secret_files"] += 1
                continue
            size = p.stat().st_size
            if total + size > MAX_WORKSPACE_BYTES or len(manifest) >= MAX_WORKSPACE_FILES:
                excluded["oversized_skipped"] += 1
                continue
            rel = p.relative_to(source)
            target = (dest / rel).resolve()
            if not target.is_relative_to(dest):
                excluded["oversized_skipped"] += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target)
            manifest[rel.as_posix()] = _sha256(p)
            total += size

    return {
        "source_root": str(source),
        "workspace_root": str(dest),
        "file_count": len(manifest),
        "total_bytes": total,
        "manifest": manifest,
        "excluded": excluded,
    }


def cleanup_workspace(target: Path, runs_dir: Path) -> None:
    """Remove a workspace only if it is strictly inside runs_dir."""
    base = runs_dir.resolve()
    resolved = target.resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise ValueError("refusing to clean workspace outside runs_dir")
    if resolved.exists():
        shutil.rmtree(resolved)
