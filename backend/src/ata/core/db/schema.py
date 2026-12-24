"""SQLite schema (Phase 0 foundation). Additive migrations only.

Stores metadata/indexes; artifacts live on FS. No secret values stored.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

SCHEMA_SQL = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    root_path TEXT NOT NULL,
    adapter_id TEXT NOT NULL DEFAULT 'mern',
    status TEXT NOT NULL DEFAULT 'connected',
    config_json TEXT NOT NULL DEFAULT '{}', -- env KEY NAMES only, never values
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS executions (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    status TEXT NOT NULL,
    trigger TEXT NOT NULL DEFAULT 'manual',
    started_at TEXT,
    finished_at TEXT,
    config_snapshot_json TEXT NOT NULL DEFAULT '{}', -- redacted
    summary_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    severity TEXT NOT NULL,
    component TEXT NOT NULL,
    log_scope TEXT NOT NULL DEFAULT 'system',
    project_id TEXT,
    execution_id TEXT,
    test_id TEXT,
    correlation_id TEXT,
    event_type TEXT,
    message TEXT,
    file TEXT,
    line INTEGER,
    stack_trace TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts);
CREATE INDEX IF NOT EXISTS idx_logs_execution ON logs(execution_id);
CREATE INDEX IF NOT EXISTS idx_logs_correlation ON logs(correlation_id);
CREATE INDEX IF NOT EXISTS idx_logs_severity ON logs(severity);
"""
