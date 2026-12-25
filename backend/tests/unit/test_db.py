from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from ata.core.db import db_session, migrate
from ata.core.db.connection import connect
from ata.core.db.schema import SCHEMA_VERSION


def test_migrate_idempotent(tmp_path):
    db = tmp_path / "ata.db"
    with db_session(db):
        pass
    with db_session(db):
        pass
    conn = connect(db)
    try:
        rows = conn.execute("SELECT version, name FROM schema_migrations").fetchall()
        assert len(rows) == 1
        assert rows[0]["version"] == SCHEMA_VERSION
    finally:
        conn.close()


def test_wal_and_busy_timeout(tmp_path):
    db = tmp_path / "ata.db"
    conn = connect(db)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert int(timeout) >= 5000
        assert int(fk) == 1
    finally:
        conn.close()


def test_concurrent_connections(tmp_path):
    db = tmp_path / "ata.db"
    with db_session(db):
        pass

    def write_one(i: int) -> None:
        conn = connect(db)
        try:
            migrate(conn)
            conn.execute(
                "INSERT INTO projects(id,name,root_path,adapter_id,status,config_json,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,datetime('now'),datetime('now'))",
                (f"p{i}", f"proj{i}", f"/tmp/{i}", "mern", "connected", "{}"),
            )
            conn.commit()
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(write_one, range(10)))

    conn = connect(db)
    try:
        count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        assert count == 10
    finally:
        conn.close()
