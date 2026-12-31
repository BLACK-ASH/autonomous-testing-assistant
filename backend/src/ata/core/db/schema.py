"""SQLite schema (Phase 0/1/2 foundation). Additive migrations only.

Stores metadata/indexes; artifacts live on FS. No secret values stored.
"""

from __future__ import annotations

SCHEMA_VERSION = 8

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
    adapter_id TEXT NOT NULL DEFAULT 'unassigned',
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
CREATE INDEX IF NOT EXISTS idx_executions_started ON executions(started_at);
CREATE INDEX IF NOT EXISTS idx_executions_project_started ON executions(project_id, started_at);
CREATE INDEX IF NOT EXISTS idx_executions_status ON executions(status);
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

CREATE TABLE IF NOT EXISTS project_profiles (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    adapter_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    profile_json TEXT NOT NULL DEFAULT '{}',
    summary_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_project_profiles_project ON project_profiles(project_id);

CREATE TABLE IF NOT EXISTS source_files (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    language TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(profile_id) REFERENCES project_profiles(id) ON DELETE CASCADE,
    UNIQUE(profile_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_source_files_profile ON source_files(profile_id);

CREATE TABLE IF NOT EXISTS symbols (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    source_file_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    exported INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(profile_id) REFERENCES project_profiles(id) ON DELETE CASCADE,
    FOREIGN KEY(source_file_id) REFERENCES source_files(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_symbols_profile ON symbols(profile_id);
CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(source_file_id);

CREATE TABLE IF NOT EXISTS surfaces (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    source_file_id TEXT,
    symbol_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(profile_id) REFERENCES project_profiles(id) ON DELETE CASCADE,
    FOREIGN KEY(source_file_id) REFERENCES source_files(id) ON DELETE SET NULL,
    FOREIGN KEY(symbol_id) REFERENCES symbols(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_surfaces_profile ON surfaces(profile_id);

CREATE TABLE IF NOT EXISTS test_cases (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    rel_path TEXT NOT NULL DEFAULT '',
    framework TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(profile_id) REFERENCES project_profiles(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_test_cases_profile ON test_cases(profile_id);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    test_id TEXT,
    correlation_id TEXT NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'INFO',
    message TEXT NOT NULL DEFAULT '',
    ts TEXT NOT NULL,
    file TEXT,
    line INTEGER,
    stack_trace TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    artifact_path TEXT,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_evidence_execution ON evidence(execution_id);
CREATE INDEX IF NOT EXISTS idx_evidence_test ON evidence(test_id);
CREATE INDEX IF NOT EXISTS idx_evidence_source ON evidence(source, severity);

CREATE TABLE IF NOT EXISTS correlations (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    evidence_id TEXT,
    kind TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.0,
    summary TEXT NOT NULL DEFAULT '',
    source_file_id TEXT,
    symbol_id TEXT,
    surface_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE,
    FOREIGN KEY(evidence_id) REFERENCES evidence(id) ON DELETE CASCADE,
    FOREIGN KEY(source_file_id) REFERENCES source_files(id) ON DELETE SET NULL,
    FOREIGN KEY(symbol_id) REFERENCES symbols(id) ON DELETE SET NULL,
    FOREIGN KEY(surface_id) REFERENCES surfaces(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_correlations_execution ON correlations(execution_id);
CREATE INDEX IF NOT EXISTS idx_correlations_evidence ON correlations(evidence_id);

CREATE TABLE IF NOT EXISTS localization_runs (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL UNIQUE,
    project_id TEXT,
    profile_id TEXT,
    status TEXT NOT NULL,
    alpha REAL NOT NULL DEFAULT 0.5,
    config_json TEXT NOT NULL DEFAULT '{}',
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL,
    FOREIGN KEY(profile_id) REFERENCES project_profiles(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_localization_runs_project ON localization_runs(project_id);

CREATE TABLE IF NOT EXISTS suspects (
    id TEXT PRIMARY KEY,
    localization_run_id TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    rank INTEGER NOT NULL,
    score REAL NOT NULL,
    score_components_json TEXT NOT NULL DEFAULT '{}',
    file_path TEXT NOT NULL,
    line_start INTEGER,
    line_end INTEGER,
    symbol_id TEXT,
    symbol_name TEXT,
    explanation_text TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT 'low',
    evidence_links_json TEXT NOT NULL DEFAULT '[]',
    baseline_scores_json TEXT NOT NULL DEFAULT '{}',
    payload_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(localization_run_id) REFERENCES localization_runs(id) ON DELETE CASCADE,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE,
    FOREIGN KEY(symbol_id) REFERENCES symbols(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_suspects_execution ON suspects(execution_id, rank);
CREATE INDEX IF NOT EXISTS idx_suspects_run ON suspects(localization_run_id);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    project_id TEXT,
    kind TEXT NOT NULL DEFAULT 'evidence_bundle',
    format TEXT NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_execution ON reports(execution_id);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at);

CREATE TABLE IF NOT EXISTS execution_queue (
    execution_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    attempt INTEGER NOT NULL DEFAULT 0,
    worker_pid INTEGER,
    enqueued_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    last_error TEXT,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_execution_queue_state ON execution_queue(state);

-- Phase 8: versioned generated test specs and suite runs (additive only).
CREATE TABLE IF NOT EXISTS generated_test_specs (
    spec_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    profile_id TEXT,
    generation TEXT NOT NULL,
    kind TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate',
    fingerprint TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    oracle_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    validation_reasons_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_generated_specs_project ON generated_test_specs(project_id, generation, status);

CREATE TABLE IF NOT EXISTS test_suite_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    execution_id TEXT,
    action TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(execution_id) REFERENCES executions(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_test_suite_runs_project ON test_suite_runs(project_id, created_at);

-- Phase 9 development-time monitoring (additive)
CREATE TABLE IF NOT EXISTS monitoring_sessions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    adapter_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    base_url TEXT,
    port INTEGER,
    sources_json TEXT NOT NULL DEFAULT '[]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    dropped_events INTEGER NOT NULL DEFAULT 0,
    persisted_events INTEGER NOT NULL DEFAULT 0,
    stats_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_monitoring_sessions_project ON monitoring_sessions(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_monitoring_sessions_status ON monitoring_sessions(status);

CREATE TABLE IF NOT EXISTS monitoring_events (
    id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL DEFAULT '2.0',
    monitoring_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    severity TEXT NOT NULL,
    ts TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    message TEXT NOT NULL,
    file TEXT,
    line INTEGER,
    stack_trace TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(monitoring_id) REFERENCES monitoring_sessions(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_monitoring_events_monitor ON monitoring_events(monitoring_id, ts);
CREATE INDEX IF NOT EXISTS idx_monitoring_events_project ON monitoring_events(project_id, ts);
CREATE INDEX IF NOT EXISTS idx_monitoring_events_corr ON monitoring_events(correlation_id);

CREATE TABLE IF NOT EXISTS stale_surfaces (
    project_id TEXT NOT NULL,
    surface_id TEXT NOT NULL,
    monitoring_id TEXT,
    rel_path TEXT NOT NULL,
    surface_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL,
    marked_at TEXT NOT NULL,
    resolved_at TEXT,
    PRIMARY KEY (project_id, surface_id),
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_stale_surfaces_project ON stale_surfaces(project_id, resolved_at);
"""
