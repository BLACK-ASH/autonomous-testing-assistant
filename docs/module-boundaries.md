# Module Boundaries (Phase 0)

## Top-level

- `backend/` — Python FastAPI service (API/orchestration/config/logging/db). Owns system state and SSE log stream.
- `dashboard/` — Next.js (React/TS/Tailwind) UI. Talks to backend via REST + SSE only.
- `runner/` — Node/TS helper package for Playwright/MERN integration. Invoked by backend later via documented JSON stdio contract (no secrets).
- `docs/` — architecture, decisions, research plan, validation.
- `data/` (gitignored) — local SQLite DB, logs, run artifacts.

## Backend (`backend/src/ata/`)
- `api/` — FastAPI routes/schemas; no business logic beyond request handling.
- `core/config/` — settings (ports/data dirs), guards (Saher port block).
- `core/logging/` — structlog setup, redaction, SSE broker.
- `core/db/` — sqlite3 connection + schema/migrations (small repo layer).
- `projects/adapters/` — `ProjectAdapter` interface + MERN adapter (Phase 1).
- `analysis/` — Tree-sitter indexing/surface discovery (Phase 1+).
- `execution/` — orchestrator/runners (Phase 2).
- `evidence/correlation/localization/reporting/` — Phase 2-4.

## Contracts / rules
- No microservices. Local-first.
- No secrets/env values persisted or logged; key names only.
- Dashboard never reads target-project secrets.
- Runner receives only explicit, redacted payloads; returns JSON responses.
- Default ports: API 8100, dashboard 3100 (configurable), never Saher ports.
