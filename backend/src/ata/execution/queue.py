"""Durable execution queue: atomic state transitions and restart reconciliation."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ata.core.db import db_session

TERMINAL = frozenset({"passed", "failed", "cancelled", "blocked", "timeout"})
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelling", "completed"}),
    "running": frozenset({"cancelling", "completed"}),
    "cancelling": frozenset({"completed"}),
    "completed": frozenset(),
}


class TransitionError(RuntimeError):
    """Raised when a queue transition would duplicate or corrupt an execution."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def begin_immediate(conn: Any) -> None:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


_begin = begin_immediate


def enqueue(conn: Any, execution_id: str, enqueued_at: str | None = None) -> None:
    """Atomically insert a new queued execution; refuses duplicates."""
    _begin(conn)
    try:
        cur = conn.execute(
            "INSERT INTO execution_queue(execution_id,state,enqueued_at) VALUES (?, 'queued', ?)",
            (execution_id, enqueued_at or _now()),
        )
    except sqlite3.IntegrityError as err:
        raise TransitionError(f"duplicate execution {execution_id}") from err
    if cur.rowcount != 1:
        raise TransitionError(f"duplicate execution {execution_id}")


def transition(
    conn: Any,
    execution_id: str,
    target_state: str,
    *,
    execution_status: str | None = None,
    finished_at: str | None = None,
    last_error: str | None = None,
) -> bool:
    """Validate and apply a queue transition atomically; returns False for legacy rows."""
    _begin(conn)
    row = conn.execute(
        "SELECT state FROM execution_queue WHERE execution_id=?", (execution_id,)
    ).fetchone()
    if row is None:
        return False
    current = row["state"]
    if target_state not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise TransitionError(f"invalid queue transition {current}->{target_state}")
    claim_fields = (
        ", attempt=attempt+1, started_at=COALESCE(started_at, ?), worker_pid=?"
        if current == "queued" and target_state == "running"
        else ""
    )
    params: list[Any] = [target_state, finished_at, last_error]
    if claim_fields:
        params.extend([_now(), worker_pid()])
    params.extend([execution_id, current])
    conn.execute(
        "UPDATE execution_queue SET state=?, finished_at=COALESCE(?, finished_at),"
        f" last_error=COALESCE(?, last_error){claim_fields} WHERE execution_id=? AND state=?",
        params,
    )
    if execution_status is not None:
        conn.execute(
            "UPDATE executions SET status=?, finished_at=COALESCE(?, finished_at) WHERE id=?",
            (execution_status, finished_at, execution_id),
        )
    return True


def request_cancel(db_path: Path, execution_id: str) -> bool:
    """Persist cancel_requested; returns True if the execution was still active."""
    with db_session(db_path) as conn:
        _begin(conn)
        row = conn.execute(
            "SELECT state FROM execution_queue WHERE execution_id=?", (execution_id,)
        ).fetchone()
        if row is None:
            return False
        state = row["state"]
        active = state in {"queued", "running"}
        new_state = "cancelling" if active else state
        conn.execute(
            "UPDATE execution_queue SET cancel_requested=1, state=? WHERE execution_id=?",
            (new_state, execution_id),
        )
        return active


def recover_interrupted(db_path: Path, runs_dir: Path | None = None) -> list[str]:
    """Reconcile interrupted queue/execution rows to a terminal cancelled state."""
    recovered: list[str] = []
    with db_session(db_path) as conn:
        _begin(conn)
        placeholders = ",".join("?" for _ in TERMINAL)
        rows = conn.execute(
            f"""
            SELECT e.id, e.summary_json
            FROM executions e
            LEFT JOIN execution_queue q ON q.execution_id = e.id
            WHERE e.status NOT IN ({placeholders})
               OR q.state IS NULL
               OR q.state != 'completed'
            ORDER BY e.started_at
            """,
            tuple(sorted(TERMINAL)),
        ).fetchall()
        now = _now()
        for row in rows:
            eid = row["id"]
            try:
                summary = json.loads(row["summary_json"] or "{}")
            except ValueError:
                summary = {}
            if not isinstance(summary, dict):
                summary = {}
            summary.update({"recovered": True, "reason": "backend_restarted"})
            conn.execute(
                "UPDATE executions SET status='cancelled', finished_at=?, summary_json=? WHERE id=?",
                (now, _json(summary), eid),
            )
            conn.execute(
                """
                INSERT INTO execution_queue(execution_id,state,cancel_requested,attempt,enqueued_at,finished_at,last_error)
                VALUES (?, 'completed', 1, 0, ?, ?, 'backend_restarted')
                ON CONFLICT(execution_id) DO UPDATE SET
                    state='completed',
                    cancel_requested=1,
                    finished_at=excluded.finished_at,
                    last_error='backend_restarted'
                """,
                (eid, now, now),
            )
            recovered.append(eid)
    if runs_dir is not None and recovered:
        from ata.execution.workspace import cleanup_workspace

        for eid in recovered:
            workspace = runs_dir / eid / "workspace"
            if workspace.exists():
                cleanup_workspace(workspace, runs_dir)
    if recovered:
        from ata.core.logging.logger import get_logger

        get_logger("execution").warning("recovered interrupted executions", execution_ids=recovered)
    return recovered


def queue_state_for_status(status: str) -> str:
    if status in TERMINAL:
        return "completed"
    if status == "running":
        return "running"
    if status == "cancelling":
        return "cancelling"
    return "queued"


def worker_pid() -> int:
    return os.getpid()
