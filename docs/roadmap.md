# Implementation Roadmap (phased, verifiable)

Rule: no implementation until this plan is approved. Each phase ends with runnable tests + a demoable artifact + documented decisions. Feature branches off `dev`; PR/merge to `dev`; never implement on `main`.

## Phase 0 — Foundation (skeleton + contracts)  *(recommended first)*

**Goal:** runnable local skeleton with contracts, logging, DB, and empty dashboard shells.

Deliverables:
- Repo structure (`backend/`, `dashboard/`, `runner/`, `data/` gitignored), lint/test config.
- FastAPI app with health endpoint, Pydantic settings, structlog (JSON, redaction, rotation), correlation IDs.
- SQLite schema + migration/bootstrap for core entities (projects, executions, logs index).
- SSE log stream endpoint + minimal Live System Logs page proving stream works.
- Next.js dashboard shell with nav for all required pages (placeholder content).
- “No secrets in logs” redaction tests; basic CI-local scripts.

Verify: backend tests pass; dashboard builds; can stream a log event end-to-end locally.

## Phase 1 — Project connect + source analysis (MERN)

**Goal:** connect a local MERN project and produce an explainable ProjectProfile/SourceIndex.

Deliverables:
- Project registry API/UI (add/list/remove local path; no secrets stored).
- MERN adapter: detect/profile (package.json, frameworks, scripts, env key names only).
- Tree-sitter JS/TS indexing: files, symbols, imports/calls, Express route handlers, React routes/pages (best-effort).
- SurfaceMap + TestInventory discovery (existing tests).
- Project Analysis page showing structure/routes/endpoints/tests/stats.
- Unit tests on fixtures for parser/adapter; integration test for analyze flow.

Verify: analyze fixture MERN app -> routes/symbols/surfaces persisted and visible.

## Phase 2 — Test recommendation + execution + evidence capture

**Goal:** run tests and capture normalized evidence.

Deliverables:
- Rule-based test recommendations with rationale (from SurfaceMap).
- Execution orchestrator (IDs, workspace isolation copy/worktree, timeouts, cancel).
- Playwright runner (Node/TS): browser flows, console/pageerror/network/HAR/screenshot/trace capture.
- API runner (httpx): request/response capture (redacted).
- Project-test runner: run existing tests, capture output/exit.
- Backend log/trace collector (stdout/stderr + stack parse).
- Evidence normalization + storage + Error Explorer UI.
- Test Cases / Test Execution pages (select, run, live progress).

Verify: seeded failure in fixture produces browser+API+backend evidence, all correlated by execution/test IDs; original project unchanged.

## Phase 3 — Correlation + fault localization + explanation

**Goal:** rank suspicious locations with explainable evidence.

Deliverables:
- Stack/frame parser + source mapper to SourceIndex symbols.
- Route->handler and request->endpoint correlation.
- Ochiai scorer (participation/coverage inputs) + evidence-weighted scorer + combined score.
- RankedSuspect records with score components + explanation text.
- Fault Localization page (ranked list, evidence links, code snippet read-only).
- Baseline B1/B2/B3/B5 computation path for research mode.

Verify: seeded defects ranked Top-k on fixture; explanations show evidence links; scores deterministic.

## Phase 4 — History, regression, reports, hardening

**Goal:** usable developer workflow + research-ready exports.

Deliverables:
- Execution History + regression comparison (new/fixed/persistent/flaky_candidate).
- Report/export (JSON/HTML/CSV) evidence bundles per execution.
- Settings (ports, redaction, retention, runner limits).
- Security hardening pass (redaction audit, path/command allowlist tests).
- Performance/memory measurements; artifact retention.

Verify: export bundle reproducible; regression view correct; security tests pass.

## Phase 5 — Evaluation & polish

**Goal:** run experiments and produce research results.

Deliverables:
- Seeded-defect MERN fixture set + ground-truth manifest.
- Experiment runner script (baselines B0-B5, repeats, metrics).
- Results tables/CSV + write-up inputs for report.
- Documentation (setup, usage, limits, research method).

Verify: metrics computed for all baselines; results reproducible from bundle.

## Cross-cutting (every phase)

- Tests added with the code (TDD where practical).
- Structured logs + redaction.
- No secrets/env values persisted.
- Reproducible run artifacts.
- Git: feature branch -> `dev`, small commits, never `main`.

## Dependency / order notes

Phase 0 -> 1 -> 2 -> 3 -> 4 -> 5 (linear). Phase 3 depends on evidence model from 2 and source index from 1. Dashboard pages can be stubbed in 0 and filled per phase.
