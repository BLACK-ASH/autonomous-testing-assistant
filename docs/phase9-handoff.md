# Phase 9 Handoff — Development-Time Monitoring

Branch: `feat/phase-9-development-monitoring` (branched from `dev` at Phase 8 merge `7985981`).
Status: implementation, live acceptance verification, and full validation complete; merged into `dev` with `--no-ff` and pushed normally. Do **not** start Phase 10 without review.

## Discovery notes

- `dev` was clean at Phase 8 merge `7985981` (`origin/dev` matched). No `main` branch exists locally or on `origin` (`git ls-remote --heads origin` lists only `dev` and `feat/*`); `main` was never created, modified, or pushed. No force-push was used.
- `/tmp/ata-demo-mern` (originally created in Phase 8 by copying `backend/tests/evaluation/base`) disappeared from `/tmp` mid-session (OS `/tmp` cleanup). It was recreated by copying the identical tracked fixture `cp -r backend/tests/evaluation/base /tmp/ata-demo-mern` (outside the repository, never git-tracked). Its recursive SHA-256 tree hash `5bd529e3388283003249a9b04e5f50264990e3a9cd5da73705dfa468463cb8eb` was identical before and after all live monitoring runs. Editable copies for destructive source-edit tests were made under `/tmp/opencode/phase9-live/` only; no user application source inside or outside the repo was modified by monitoring.
- Ports for both ATA and monitored servers are selected exclusively via `socket.bind(("127.0.0.1", 0))` filtered by `settings.blocked_ports`. No hardcoded `{8100, 3100}` or SAHER port lists were added. Managed servers bind inside bwrap's private loopback network namespace; port reachability is never assumed from the host.

## Architecture

1. **Adapter capability & safe plan** (`backend/src/ata/projects/adapters/contract.py`, `mern.py`, `manifests/mern.json`):
   - Added declarative capability `"monitor"` (`CapabilityName`, `ALL_CAPABILITIES`, manifest, `docs/adapter-contract.md`). `MernAdapter.monitor(kind, ctx)` supports only `kind == "plan"` and returns `runtime_bindings`, per-source availability flags (`source_change` → `profile`, `backend_log` → `collect_backend_signals`, `http_exchange`/`browser` → `discover_surfaces`), and `start_argv`.
   - `_safe_node_start_argv` resolves static `npm run <sub>` indirection (up to 3 hops via `package.json` `scripts`) to `node <script>`, requires an existing `.js`/`.mjs`/`.cjs` file inside the project root, and rejects `-e/--eval/-p/--print`, short flags, shell metacharacters, `~`, `..` segments, and non-`node` executables. Python adapter remains `('detect', 'profile')` and is rejected with `CapabilityNotSupportedError` → HTTP 400. The adapter never spawns processes.

2. **Persistence (schema v8)** (`core/db/schema.py`, `connection.py`):
   - `monitoring_sessions` (identity, `project_id` FK cascade, `adapter_id`, `mode`, `status`, `base_url`, `port`, `sources_json`, `capabilities_json`, `dropped_events`, `persisted_events`, `stats_json`, `error`, `created_at`, `started_at`, `finished_at`).
   - `monitoring_events` (`id` PK, `schema_version`, `monitoring_id` FK cascade, `project_id`, `event_type`, `kind`, `source`, `severity`, `ts`, `correlation_id`, `message`, `file`, `line`, `stack_trace`, `payload_json`) with indexes on `(monitoring_id, ts)`, `(project_id, ts)`, and `(correlation_id)`. Monitoring events are stored separately from `evidence` because `evidence.execution_id` requires an `executions` row.
   - `stale_surfaces` (`(project_id, surface_id)` PK, `monitoring_id`, `rel_path`, `surface_json` snapshot, `reason`, `marked_at`, `resolved_at`) — stores surface snapshots because surface IDs change on re-indexing; resolution is by `project_id` (`resolved_at` set).

3. **Monitoring service & lifecycle** (`backend/src/ata/monitoring/service.py`):
   - Lifecycle state machine: `starting → running → stopping → stopped` with `failed` reachable from active states; terminal states never revert. `stop_session` is idempotent. Sessions left non-terminal by an API crash are recovered to `stopped` on `MonitoringService` init.
   - `start_session` validates project existence (404), `monitor` capability and per-source capability/mode allowlists (400), active-session cap (8 → 409), URL policy, and target reachability. Failures after row creation persist a `failed` row with redacted `error` and clean up owned processes and workspace.
   - Runs on `app.state.monitoring_service` in `api/app.py` lifespan; `shutdown()` stops all active sessions in `finally` after `yield` (via `asyncio.to_thread` so blocking joins never stall the event loop). Start/stop/reanalyze route handlers are synchronous `def` endpoints (FastAPI threadpool) for the same reason.

4. **Managed vs attached isolation model**:
   - **Managed**: bwrap `--unshare-all` gives the sandbox a private loopback network namespace unreachable from the host, so the app server, HTTP probes, and browser runner all run **inside one verified bwrap sandbox** supervised by `backend/src/ata/monitoring/sandbox_supervisor.py` (`apply_resource_limits()`, clean child env, `ATA_FIXTURE_PORT`/`PORT` set to the allocated port, continuous stdout/stderr drain threads, TCP readiness probe, final cleanup on SIGTERM/SIGINT). The server runs from an isolated `prepare_workspace` snapshot copy under `runs_dir/<monitoring_id>/workspace`; `start_argv[0]` is rewritten to `/opt/ata/node/bin/node`. Workspace copy is removed on stop; `artifacts/` are retained like executions.
   - **Attached**: runs against an already-running loopback app validated by `_check_base_url` (loopback HTTP only, explicit non-blocked port, no credentials/query/fragment) and TCP connect check (unreachable → `failed` row + 400). Runs host-side read-only HTTP probes, a host runner `monitor_browser` (Playwright `context.route` loopback guard enforced), and source watching. Attached sessions never spawn, kill, or modify the target app (verified live). `backend_log` is managed-only.

5. **Unified Event Protocol v2** (`monitoring/events.py`, `service.py`):
   - Every event has `schema_version: "2.0"`, stable `id` (`mevt_<16hex>`, generated once before both SQLite `INSERT OR IGNORE` and SSE publish — only `rowcount > 0` inserts are published so SSE and REST always share identical IDs), `event_type` (`source_change`, `backend_log`, `http_exchange`, `browser_console`, `browser_page_error`), `ts`, `monitoring_id` (also mirrored as `id` on session rows; response envelope is `{"monitoring": {...}}` because redaction intentionally masks any dict key containing `session`), `project_id`, `source` (`backend`/`api`/`browser`/`system`), `correlation_id`, `severity`, redacted `message`, `file`, `line`, `stack_trace`, and redacted size-bounded `payload` (≤64 KB).
   - Legacy-compatible `kind` (`evidence.KINDS`) and `source` (`evidence.SOURCES`) values are set on every event so existing `normalize_evidence` normalizes all five types unchanged (unit-tested). Dedicated SSE event names: `monitoring` (v2 events) and `monitoring_status` (lifecycle + initial `connected`), over HTTP SSE (not WebSockets) so `LocalOriginAuthMiddleware` protects every stream.

6. **Redaction & correlation**:
   - Redaction happens in `build_event` (`redact_multiline` on message/stack/file, `redact_event_dict` on payload including `settings.redaction_extra_keys`), again inside the sandbox recorder before writing `events.jsonl`, again in `LogBroker.publish` before SSE fan-out, and via `redact_response` on REST responses. `BackendLogNormalizer` handles plain text, ISO-prefixed timestamps (preserved into `ts`), JSON structured logs (`level`/`severity`/`lvl`, `message`/`msg`, `correlation_id`/`correlationId`/`request_id`/`requestId` extracted, remaining fields in `payload.fields`), explicit `correlation_id=`/`request_id=` text IDs, and multi-line stack frame grouping sharing the error's `correlation_id`. First stack frames map to indexed files/symbols (`map_frame_to_source`); HTTP exchanges map to indexed API surfaces (`map_http_to_surface` plus handler-name symbol fallback for `line_start`).
   - Correlation: explicit request/correlation IDs win when present; otherwise `window_correlation` buckets events into deterministic 2-second windows (`corr_<sha256(monitoring_id:bucket)[:12]>`) so backend logs, HTTP exchanges, and browser events from the same burst share a `correlation_id` queryable via REST and SSE.

7. **Source watching & stale surfaces** (`monitoring/source_watch.py`):
   - Polls `iter_source_files` (excludes `node_modules`, checks symlink/root boundaries) every 0.5 s, comparing `(mtime_ns, size)` and sha256 for files ≤2 MB. Partial/failed directory walks return `None` and are never diffed (no false mass deletions).
   - Emits `source_change` events with `rel_path`, `change_type` (`added`/`modified`/`deleted`), `sha256`, `indexed`, `source_file_id`, associated `symbols` (≤50), associated `surfaces`, `stale_surface_ids`, `reanalysis_required: true`, and upserts affected `api_endpoint`/`route` surfaces into `stale_surfaces` with `resolved_at = NULL`.
   - Re-analysis resolves stale surfaces via `POST /api/monitoring/reanalyze` and via existing `POST /api/projects/{id}/analyze` (both update `resolved_at`).

8. **Queue & reliability**:
   - Per-session bounded `queue.Queue(maxsize=1000)`; producers use `put_nowait` only (`MonitoringService.offer`) and increment `dropped_events` on overflow (or transform/persist failure) — never blocking the monitored app or runner. Counters and `stats.queue_depth` are persisted and exposed live in session REST responses and event list responses (`dropped_events`).

9. **HTTP API & Dashboard Diagnose**:
   - `backend/src/ata/api/routes/monitoring.py` (`/api/monitoring`): `GET /capabilities`, `POST /sessions` (`extra="forbid"`), `GET /sessions`, `GET /sessions/{id}`, `POST /sessions/{id}/stop`, `GET /events`, `GET /sessions/{id}/events`, `GET /stale-surfaces`, `POST /reanalyze`, `GET /stream` (SSE with filter validation and 15 s heartbeat/disconnect cleanup copied from `logs.py`). All endpoints pass through `LocalOriginAuthMiddleware` (token/session cookie, Host/Origin checks) and `redact_response`.
   - `dashboard/src/app/diagnose/page.tsx` (+ `NAV_ITEMS` and typed `api.ts` helpers): project picker with capability status/reason, managed/attached mode selector, loopback `base_url` input for attached, per-mode source checkboxes (`backend_log` disabled in attached), start/stop buttons, session table with status/error/mode/port/dropped/persisted counters, live SSE stream with dedup by ID and reconnect button, `event_type`/`source`/`correlation_id`/text filters, timestamps/sources/correlation IDs/source references (`file:line` + mapped symbol/surface), expandable redacted JSON payload and stack traces, dropped-event counter, and a stale-surfaces card with one-click Re-analyze.

10. **Runner action** (`runner/src/monitor.ts`, `protocol.ts`, `index.ts`):
    - `monitor_browser` (async runner v0.2 action) launches headless Chromium with `--no-sandbox`, `serviceWorkers: "block"`, **no HAR/trace recording**, and a `context.route` guard allowing only loopback HTTP and `data:`/`blob:` URLs. Streams `console_error` (error/warning), `page_error` (with stack), and loopback `http_exchange` (method, pathname-only path, query-stripped URL, status, duration, content-type, resource_type, `initiator: "browser"`; `requestfailed` emitted only for loopback URLs so policy aborts of external URLs are never reported as app errors). Writes redacted `monitor-events.jsonl` (no cookies/authorization headers), handles SIGTERM/SIGINT cleanly.

## Shortcuts taken (documented in code with `# shortcut:` comments)

- Polling source watcher (stdlib mtime scan every 0.5 s) instead of native inotify — ~0.5 s latency, well inside the 2 s SLA.
- Managed servers run from an isolated snapshot workspace copy and report edits via `source_change`/stale surfaces rather than hot-reloading the running server or touching user source.
- Managed `start_argv` supports direct `node <script>` and static `npm run <script>` chains resolving to `node <script>` (bwrap mounts the node binary, not the npm CLI); non-conforming scripts fail closed.
- Attached mode cannot read another process's stdout/stderr pipes, so `backend_log` is managed-only.
- HTTP capture uses browser network events and read-only GET probes of concrete indexed GET surfaces (no MITM proxy; request/response bodies and cookies are not captured; response preview is capped at 256 chars of redacted JSON/text for probes).

## Security & boundary guarantees

- bwrap isolation (`--unshare-all` verified in `/proc` cmdline during live run, `verify_isolation` with adapter `runtime_bindings`, clean env, `--unshare-all` loopback-only network) is unchanged; managed sandbox port was verified unreachable from the host.
- No arbitrary command execution: start commands come only from validated adapter plan tokens, re-validated inside `sandbox_supervisor._validate_job`. `npm run` shell indirection, `-e`/`--eval`, shell metacharacters, and path escapes are rejected.
- Existing auth token/session cookie, Host/Origin checks, path policy, redaction keys, durable execution queue, retention, and Python adapter capabilities (`detect`, `profile` only) are preserved and covered by regression tests plus live checks (401 without token, 403 hostile Origin, 400 non-loopback/credential/port-3000 `base_url`, 400 `backend_log` in attached mode, 400 unknown source, 422 extra body fields, 400 Python adapter monitoring).

## Validation results

- Backend: `.venv/bin/python -m pytest -q` → **226 passed** (includes 14 new monitoring protocol/redaction/queue/capability unit tests in `tests/unit/test_monitoring_protocol.py` and 6 integration tests in `tests/integration/test_monitoring_api.py` covering managed full stream, SSE/REST ID parity, <2 s source changes, redaction in raw SQLite/REST/SSE, stale re-analysis, cleanup on stop and lifespan shutdown, attached survival & validation failures, capability/auth/origin guards, and queue-overflow drop counter exposure). `ruff check` clean on all new/changed files.
- Runner: `npm run check && npm test` → TypeScript clean, **19/19 passed** (includes 3 `monitor.test.ts` tests: contract, non-loopback/artifact path rejection, live browser capture + secret redaction + external URL blocking + no HAR).
- Dashboard: `npx tsc --noEmit && npm run build` → clean; `/diagnose` statically prerendered.

### Live end-to-end verification (real uvicorn subprocess, bwrap, Chromium, SSE, SQLite)

Script: `/tmp/opencode/phase9_live_verify.py` (ephemeral ports only, token auth + real `EventSource`-equivalent HTTP SSE reader, managed + attached + direct fixture sessions + SIGTERM shutdown).

| Criterion | Live result |
|---|---|
| `source_change` emitted < 2 s after editing `server/routes/users.js` | **0.502 s** via SSE |
| Managed startup (`starting` → `running` after in-sandbox server ready) | 0.575 s |
| Managed unified stream event types | All **5** types (`source_change`, `backend_log`, `http_exchange`, `browser_console`, `browser_page_error`), 31 events |
| SSE ↔ persisted ID parity | 31/31 streamed event IDs found in REST/SQLite |
| Correlation IDs | Shared `corr_` window IDs across ≥3 event types; explicit `request_id=req_live_77777777` preserved across structured JSON and stderr backend logs |
| Secret redaction before persistence & streaming | 5 injected secrets (client JS, backend stderr, JSON `sessionToken`, URL/body credentials) absent from raw SQLite file bytes, REST JSON, and raw SSE text (`[REDACTED]` present) |
| Stale surfaces & re-analysis | 5 surfaces marked stale for edited route file; `POST /api/monitoring/reanalyze` resolved all (0 unresolved); `/api/projects/{id}/analyze` also resolves |
| Attached mode | `backend_log` 400; `source_change`, `http_exchange`, `browser_console`, `browser_page_error` all observed; target app survived monitoring stop; unreachable `base_url` → 400 and `failed` DB row |
| Managed isolation | bwrap `/proc` argv contains `--unshare-all`; sandbox app port unreachable from host; sandbox workspace deleted after stop |
| Stop & shutdown cleanup | Stop idempotent; no leaked bwrap/node/chromium processes; SIGTERM to uvicorn completed lifespan shutdown (`Application shutdown complete` / `Finished server process`; uvicorn 0.58 re-raises SIGTERM after restoring handlers, exit code `-15`), DB session rows `stopped`, workspaces removed |
| User app source untouched | `/tmp/ata-demo-mern` recursive SHA-256 `5bd529e3…cb8eb` identical before and after direct monitoring |

## Commits on `feat/phase-9-development-monitoring`

- `9a5c84f` `feat(adapters): add declarative monitor capability with safe node start plan`
- `0b174e4` `feat(db): add monitoring sessions, events, and stale surfaces schema v8`
- `1983c87` `feat(runner): add monitor_browser streaming action with loopback guard`
- `32e3bbe` `feat(monitoring): add Phase 9 development-time monitoring service and API`
- `4ad698f` `feat(dashboard): add Diagnose page for Phase 9 development monitoring`
- `c68bee6` `fix(monitoring): resolve line numbers for mapped HTTP handler surfaces`
- Docs commit (`docs(phase-9): add phase 9 handoff report`) follows.

## Remaining limitations

- `source_change` surfaces reflect the indexed snapshot at emission time; if multiple files change before re-analysis, `stale_surfaces` accumulates affected surfaces and `reanalyze` refreshes them together. Inline route handlers (`<inline>`) map HTTP exchanges to `file` + `surface_id`/`route_path` without a symbol `line` (`line` is nullable in Protocol v2).
- Managed monitoring runs the app from a snapshot copy rather than hot-reloading on edits; source edits intentionally mark surfaces stale for explicit re-analysis.
- Browser monitoring opens the app root URL `/` once per session (optional reload interval is supported by the runner action but not enabled by default).
- Pre-existing `dashboard/tsconfig.tsbuildinfo` is untracked build output and was left uncommitted.
