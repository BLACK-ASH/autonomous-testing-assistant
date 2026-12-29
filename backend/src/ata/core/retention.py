"""Phase 4: bounded evidence retention with strict filesystem boundaries."""

from __future__ import annotations

import re
import shutil
from datetime import UTC, datetime, timedelta
from typing import Any

from .db.connection import db_session

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def _validate_id(execution_id: str) -> str:
    eid = str(execution_id)
    if not _SAFE_ID_RE.fullmatch(eid) or ".." in eid or eid in {".", ".."}:
        raise ValueError("invalid execution id for cleanup")
    return eid


def _parse_ts(value: Any, now: datetime) -> datetime:
    try:
        s = str(value or "").strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return now


def cleanup_execution(settings: Any, execution_id: str) -> dict[str, Any]:
    """Delete one execution's run directory and DB rows; never touch outside runs_dir."""
    eid = _validate_id(execution_id)
    root = settings.runs_dir.resolve()
    target = settings.runs_dir / eid
    if target.is_symlink() or target.parent.resolve() != root:
        raise ValueError("refusing cleanup outside runs_dir")
    resolved = target.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("refusing cleanup outside runs_dir")
    if target.exists() and not target.is_dir():
        raise ValueError("unexpected non-directory in runs_dir")
    # Delete DB rows (and FK cascades) first so a filesystem failure cannot leave orphaned rows.
    with db_session(settings.db_path) as conn:
        conn.execute("DELETE FROM executions WHERE id = ?", (eid,))
    if target.exists():
        shutil.rmtree(target)
    return {"execution_id": eid, "deleted": True}


def apply_retention(settings: Any, *, now: str | datetime | None = None) -> dict[str, Any]:
    """Prune executions older than retention_days or beyond retention_max_runs."""
    if not getattr(settings, "retention_enabled", True):
        return {"enabled": False, "deleted_count": 0, "deleted": []}
    now_dt = _parse_ts(now, datetime.now(UTC)) if isinstance(now, str) else (now or datetime.now(UTC))
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=UTC)
    cutoff = now_dt - timedelta(days=int(settings.retention_days))
    max_runs = int(settings.retention_max_runs)
    with db_session(settings.db_path) as conn:
        rows = conn.execute("SELECT id, started_at FROM executions ORDER BY started_at DESC, id DESC").fetchall()
    doomed: list[str] = []
    for idx, row in enumerate(rows):
        ts = _parse_ts(row["started_at"], now_dt)
        if idx >= max_runs or ts < cutoff:
            doomed.append(str(row["id"]))
    deleted: list[str] = []
    for eid in doomed:
        try:
            cleanup_execution(settings, eid)
            deleted.append(eid)
        except (ValueError, OSError) as e:
            from .logging.logger import get_logger

            get_logger("retention").warning("retention cleanup skipped", execution_id=eid, error=str(e))
            continue
    return {"enabled": True, "deleted_count": len(deleted), "deleted": deleted}
