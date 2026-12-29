# Data Model & Logging

## 1. Storage layout

```
data/                      (gitignored)
  ata.db                   (SQLite, WAL mode)
  logs/
    system/                (app logs, rotated)
    executions/<exec_id>/  (per-run captured logs)
  runs/<exec_id>/          (artifacts: screenshots, traces, HAR, reports, coverage)
```

- DB = source of truth for metadata/indexes. FS = large/immutable artifacts.
- Application/system logs separate from connected-project execution logs (different dirs + `log_scope` field).

## 2. SQLite entities (proposed)

All IDs text (ULID). Timestamps ISO-8601 UTC. JSON columns for structured payloads (kept small; big payloads on FS).

### `projects`
- `id`, `name`, `root_path` (local), `adapter_id` (mern), `created_at`, `updated_at`
- `config_json` (allowed commands, port range, start command, env_key_names_only[], notes)
- `status` (connected|error)

### `project_profiles` (snapshot per analysis)
- `id`, `project_id`, `created_at`
- `frameworks_json`, `services_json`, `endpoints_summary_json`, `test_frameworks_json`
- `source_index_ref` (path/hash), `stats_json`

### `source_files` / `symbols`
- `source_files`: `id, project_id, profile_id, rel_path, language, hash, loc`
- `symbols`: `id, source_file_id, kind(function|class|component|route_handler|middleware), name, start_line, end_line, signature, exported, metadata_json`

### `surfaces` (discovered test surface)
- `id, project_id, profile_id, kind(route|page|api_endpoint|form|auth_flow), method, path_or_selector, handler_symbol_id? , source_ref_json, discovery_meta_json`

### `test_cases`
- `id, project_id, profile_id`
- `source` (existing|recommended|generated)
- `kind` (browser|api|project_test)
- `title`, `description`, `rationale` (explainable rule/id), `target_surface_ids_json`
- `spec_json` (steps/assertions/command), `status` (draft|ready|disabled)

### `executions`
- `id, project_id, profile_id, trigger` (manual|regression|research)
- `status` (queued|running|passed|failed|error|cancelled)
- `started_at, finished_at, duration_ms`
- `workspace_path` (disposable copy/worktree), `config_snapshot_json` (redacted)
- `summary_json` (counts), `baseline_id?`

### `execution_tests` (per test case in an execution)
- `id, execution_id, test_case_id`
- `status` (passed|failed|error|skipped), `duration_ms`
- `failure_message`, `failure_type`, `evidence_ref_json`

### `evidence`
- `id, execution_id, execution_test_id? , project_id`
- `type` (console_error|network_failure|http_request|http_response|screenshot|trace|har|api_failure|backend_exception|stack_trace|test_output|coverage)
- `severity`, `timestamp`
- `correlation_id`, `test_id?`
- `source_location_json` (file,line,col when known), `symbol_id?`
- `artifact_path?` (FS), `payload_json` (small normalized data; redacted)
- `hash` (dedupe)

### `findings` / `suspects`
- `findings`: `id, execution_id, execution_test_id, kind, title, summary, related_evidence_ids_json, status`
- `suspects`: `id, finding_id, symbol_id?, file_path, line_start, line_end`
  - `score` (0..1), `score_components_json` (ochiai, stack_trace, evidence_weight, support counts)
  - `rank`, `explanation_text`, `evidence_links_json`

### `logs` (index; full logs also on FS/stream)
- `id, ts, severity, component, project_id?, execution_id?, test_id?, correlation_id?`
- `message`, `event_type`, `file?, line?, stack_trace?`
- `payload_json` (redacted), `log_scope` (system|project_execution)

### `reports` / `baselines`
- `reports`: `id, execution_id?, project_id, kind, format, path, created_at, metadata_json`
- `baselines`: `id, project_id, name, config_json, created_at` (for research comparisons)
- `evaluation_runs`: `id, baseline_id, execution_id, metric_name, value, metadata_json`

## 3. Structured logging architecture

### Common fields (all components)
`timestamp`, `severity` (DEBUG/INFO/WARN/ERROR), `component`, `log_scope` (system|project_execution), `project_id`, `execution_id`, `test_id`, `correlation_id`, `event`, `message`, `error_type`, `stack_trace`, `file`, `line`, `duration_ms`, `artifact_path`.

### Python (structlog)
- Processors: add timestamp, severity, logger name, contextvars-bound IDs, exception/stack formatter, **redaction processor** (scrub values for keys matching secret denylist; scrub Authorization/Cookie/set-cookie headers; scrub URL query tokens).
- Output: JSON lines to rotating file (`data/logs/system/app.jsonl`, size/time rotation) + console in dev; also index important events to `logs` table.
- Context binding: `correlation_id/execution_id/test_id/project_id` bound per task/request.

### Node/TS runner (Pino)
- Same field schema; child loggers carry correlation/execution/test IDs.
- JSON lines to per-execution file + streamed to backend over stdio/HTTP.
- Redaction via Pino redact paths + custom sanitizer for env/header/body secrets.

### Browser/Playwright
- Capture `page.on('console')`, `page.on('pageerror')`, `requestfailed`, response >= 400.
- Normalize into Evidence + log events with `component=playwright`, same IDs.

### Live streaming
- Backend tails/in-memory-publishes log events to SSE endpoint `/api/logs/stream` (filters: `severity`, `component`, `project_id`, `execution_id`, `correlation_id`, `test_id`; all optional, exact-match, combined with AND; invalid or unknown values return HTTP 400).
- Dashboard Live System Logs page subscribes; supports pause/search/filter/export.

### Separation & safety
- `log_scope=system` for ATA internals; `log_scope=project_execution` for target app/test output.
- Never log env var values or credential material; only key names. Redaction applied before persist/stream/export.

## 4. Retention / export
- Configurable rotation (size/count). Execution artifacts kept until user deletes/exported.
- Export: selected logs as JSONL/CSV; evidence bundle as JSON/HTML + artifact folder.
