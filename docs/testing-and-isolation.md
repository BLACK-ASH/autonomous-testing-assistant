# Testing Strategy & Execution Isolation

## 1. Goals

- Verify the assistant itself (unit/integration/e2e/security).
- Ensure target-project execution is safe, isolated, reproducible, and non-destructive.
- Support research measurements (deterministic runs, artifact capture).

## 2. Test layers (for ATA itself)

### Unit (pytest / vitest)
- Parsers: Tree-sitter extraction (routes, symbols, imports, call edges) from fixture snippets.
- Normalizers: stack-trace parsing (Node/Chrome/Playwright formats), HTTP/log evidence normalization.
- Scoring: Ochiai formula, evidence-weighted score, combined score, tie-breaking (golden fixtures).
- Correlation: frame->symbol mapping, URL->route handler mapping.
- Redaction: secrets/tokens/headers/env values scrubbed (property-style cases).
- Config/ID/time utilities.

### Integration (pytest + FastAPI TestClient/httpx)
- API contracts (Pydantic schemas) for projects/analysis/executions/evidence/findings/logs/reports.
- SQLite repository CRUD + migrations.
- Orchestrator state machine (queued->running->passed/failed/cancelled) with faked runners.
- SSE log streaming endpoint emits filtered events.
- Adapter detection/profile on sample MERN fixture repos (small local fixtures in `tests/fixtures/`).

### End-to-end (Playwright for dashboard; subprocess for CLI/API flow)
- Smoke: connect sample project -> analyze -> run a known-failing test -> see evidence + ranked suspect + logs in dashboard.
- Runs against a tiny bundled sample MERN fixture app (local, no external services) started on ephemeral port.
- Dashboard e2e: key pages render, filters work, live log stream updates.

### Security tests
- Redaction: ensure no secret values appear in DB/logs/artifacts/exports/stream for seeded secrets.
- Path safety: project path must be explicit allowed local dir; no path traversal in artifact/export endpoints.
- Isolation: target tests run in disposable workspace; original project unchanged (hash/mtime check).
- Command allowlist: only adapter-declared commands run; no shell injection (argv form, no `shell=true`).
- Port safety: runner refuses Saher/conflicting ports; selects free ephemeral port.

### Non-functional
- Determinism: same fixture+inputs => same scores/ranking.
- Performance budget (smoke): analysis of small fixture < N seconds; memory bounded (record).

## 3. Execution isolation (target projects)

| Risk | Control |
|---|---|
| Mutating user's source | Run in disposable workspace: `git worktree` (preferred if git repo) or temp copy; mark read-only except workspace. Never write to original. |
| Leaking secrets | Do not copy `.env`/secret files by default. Pass only synthetic env allowlist. Redact values matching `SECRET|TOKEN|PASSWORD|KEY|COOKIE|AUTH` (configurable). Record key names only. |
| Port conflicts (Saher) | Default port range excludes 80,3000,4000,6379,8001,27017; probe-before-bind; allocate per run. |
| Runaway processes | Per-process timeout; process group kill on cancel/timeout; capture exit reason. |
| Dangerous commands | Command specs from adapter only (no arbitrary shell from UI). Args array, cwd pinned to workspace. |
| Network side effects | Default: allow localhost only for target app under test; external network configurable/off for deterministic runs (documented). |
| Artifact bloat | Size caps for logs/bodies; trace/screenshot only on failure or when enabled; retention config. |
| Privilege | No sudo; no docker required. Optional Docker sandbox for target app is a future opt-in (not default). |

## 4. Reproducibility

- Each execution stores: git commit (if any), workspace snapshot ref, config snapshot (redacted), tool versions, command lines (redacted), timestamps, env key names.
- Artifacts immutable under `data/runs/<execution_id>/`.
- “Re-run” creates a new execution linked to same plan/baseline.

## 5. Test data / fixtures

- `tests/fixtures/mern_small/` — tiny Express+React app with seeded defects (e.g., wrong route handler, missing null check, UI console error). Used for unit/integration/e2e and research baselines.
- No real secrets; synthetic `.env.example` only.
- Fixture apps run on ephemeral ports.

## 6. CI/local developer workflow (later)

- `make test` / scripts: lint (ruff, eslint), typecheck (mypy/pyright optional, tsc), unit, integration.
- E2E optional/heavier (Playwright browsers installed locally; already present).
- No CI required for planning; local-first.

## 7. TDD guidance

- New module: write failing unit test for contract/behavior first (parsers, scorers, normalizers, redaction).
- Bug fixes: reproduce with failing test, then fix.
- Keep tests deterministic (no real network, fixed clocks where needed).
