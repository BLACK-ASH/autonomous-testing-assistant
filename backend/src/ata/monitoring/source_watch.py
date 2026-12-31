"""Polling scanner over indexed JS/TS source files."""

from __future__ import annotations

from pathlib import Path

from ata.analysis.source_index import iter_source_files

# shortcut: stdlib mtime polling over indexed JS/TS files instead of inotify, upgrade to native fs events if trees exceed current index size or sub-100ms latency is needed


def scan_files(root: Path) -> dict[str, tuple[int, int]] | None:
    """Return rel_path -> (st_mtime_ns, st_size) or None when the tree cannot be fully walked."""
    if not root.is_dir():
        return None
    out: dict[str, tuple[int, int]] = {}
    try:
        for p in iter_source_files(root):
            try:
                st = p.stat()
                out[p.relative_to(root).as_posix()] = (st.st_mtime_ns, st.st_size)
            except (OSError, ValueError):
                continue
    except OSError:
        # Partial walks must never be diffed against a baseline (would emit false mass deletions).
        return None
    return out


def diff_files(prev: dict[str, tuple[int, int]], curr: dict[str, tuple[int, int]]) -> list[tuple[str, str]]:
    changes: list[tuple[str, str]] = []
    for rel in sorted(set(prev) | set(curr)):
        if rel not in prev:
            changes.append((rel, "added"))
        elif rel not in curr:
            changes.append((rel, "deleted"))
        elif prev[rel] != curr[rel]:
            changes.append((rel, "modified"))
    return changes
