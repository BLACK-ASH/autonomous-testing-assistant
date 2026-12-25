"""Small sqlite3 connection/repository layer (stdlib)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .schema import SCHEMA_SQL, SCHEMA_VERSION


def connect(db_path: Path, *, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=busy_timeout_ms / 1000, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA foreign_keys=ON")
    journal = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if str(journal).lower() != "wal":
        conn.close()
        raise RuntimeError(f"sqlite journal_mode must be WAL, got: {journal}")
    return conn


def _exec_script(conn: sqlite3.Connection, script: str) -> None:
    for stmt in script.split(";"):
        s = stmt.strip()
        if s:
            conn.execute(s)


def migrate(conn: sqlite3.Connection) -> int:
    # Serialize migrations across processes/connections.
    conn.execute("BEGIN IMMEDIATE")
    try:
        _exec_script(conn, SCHEMA_SQL)
        row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
        current = int(row["v"]) if row and row["v"] is not None else 0
        if current < SCHEMA_VERSION:
            conn.execute(
                "INSERT OR REPLACE INTO schema_migrations(version, name, applied_at) "
                "VALUES (?, ?, datetime('now'))",
                (SCHEMA_VERSION, "phase3_correlation_localization"),
            )
            current = SCHEMA_VERSION
        conn.commit()
        return int(current)
    except Exception:
        conn.rollback()
        raise


@contextmanager
def db_session(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        migrate(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
