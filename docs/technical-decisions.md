# Technical Decisions

## Confirmed (from user) — treated as constraints

| Area | Decision | Justification |
|---|---|---|
| Dashboard | Next.js + React + TypeScript + Tailwind | Mandatory rich interactive UI; SSR not required but Next gives structure/routing/build. |
| Backend API | Python + FastAPI + Pydantic | Typed contracts, async, easy WS/SSE, fast to build local API. |
| Inference | Python, explainable/reproducible (no paid LLM) | Reproducible scores, auditable formulas (Ochiai/evidence weighting). |
| Source parsing | Tree-sitter (JS/TS) | Accurate structural parsing for routes/symbols/calls; stack-independent method (grammars per language). |
| Browser automation | Playwright | Console/network/HAR/screenshot/trace capture; already installed (CLI 1.66.1). |
| Project integration | Node.js + TypeScript | Natural fit for MERN projects and Playwright runner/helpers. |
| DB | SQLite | Local-first, zero server, reproducible single-file artifact. |
| Logging | structlog (Py), Pino (Node) | Structured JSON logs, context binding, low overhead. |
| Live comms | WebSockets or SSE | Live logs/progress; see choice below. |
| Initial adapter | MERN | First target; interface remains stack-independent. |

## Decisions proposed (need confirmation where noted)

| Decision | Choice | Why | Alternatives |
|---|---|---|---|
| Live transport | **SSE for log/progress stream + REST for commands** (WS optional later) | SSE is one-way, simple, auto-reconnect, no WS infra; fits “stream logs/progress”. WS only if we need bidirectional interactive control. | WS (bidirectional but more state); polling (wasteful). *Confirm: SSE acceptable?* |
| Python packaging | `uv` or `pip` + `pyproject.toml` (PEP 621), src layout | Reproducible; minimal. | poetry (heavier). |
| Node packaging | `pnpm` or `npm` workspaces only if needed; else separate `package.json` per `dashboard/` and `runner/` | Keep simple; no monorepo tooling unless needed. | turborepo (unnecessary). |
| Tree-sitter bindings | `tree-sitter` py package + `tree-sitter-javascript`/`tree-sitter-typescript` grammars | Runs in Python analysis pipeline; no native build beyond pip wheels. | Node tree-sitter (splits analysis). |
| Playwright execution | Node/TS runner script invoked by orchestrator (JSON over stdio/file) | Uses Playwright natively; isolates browser concerns. | Python playwright (extra dep; user listed Node.js+Playwright). |
| API testing | `httpx` (Python) | Simple, async-capable, good request/response capture. | requests (sync only). |
| Data access | `sqlite3` stdlib + small query layer (or `SQLModel`/`SQLAlchemy` lightweight) | Minimal deps; explicit. *Recommend stdlib + Pydantic models for row mapping.* | full ORM (heavier). |
| Schema migrations | simple versioned SQL migration scripts | Small schema, transparent. | Alembic (overkill now). |
| Artifact store | filesystem `data/runs/<id>/` + SQLite index | Large artifacts (traces/screenshots/HAR) belong on FS; DB stores metadata/paths. | DB blobs (bloats DB). |
| IDs/correlation | ULID/UUID4 for execution/correlation IDs | Unique, sortable (ULID nice for time ordering). | ints (leak ordering across projects). |
| Dashboard styling | Tailwind + small headless components (no heavy UI kit required) | Fast, local, consistent. | component library (extra dep). |
| Charts | lightweight (Recharts) only if needed for history/metrics | Optional; keep minimal. | heavy chart suites. |
| Report export | JSON + HTML (self-contained) + CSV for metrics | Useful & portable. | PDF (heavy dep). |
| Config/secrets | `.env` for tool config only (gitignored); target-project secrets NEVER copied; record key names only | Meets “never expose credentials/tokens/env values”. | — |

## Dependency baseline (proposed, minimal)

Python (backend): `fastapi`, `uvicorn`, `pydantic`, `pydantic-settings`, `structlog`, `httpx`, `tree-sitter`, `tree-sitter-javascript`, `tree-sitter-typescript`, `aiosqlite` (or stdlib sqlite3), `pytest`, `pytest-asyncio`, `ruff`.

Node (dashboard): `next`, `react`, `react-dom`, `typescript`, `tailwindcss`, `pino` (if any node-side logging) / browser console -> backend. 

Node (runner): `typescript`, `@playwright/test` or `playwright`, `pino`, `tree-sitter` (only if Node-side AST assist needed; prefer Python-only parsing).

*No dependency to be installed during planning; exact versions pinned at implementation time.*

## Explicit non-choices (avoid)

- No Redis/Postgres/Elasticsearch/queue brokers (SQLite + in-process is enough).
- No Docker required to run the tool itself (Docker optional only for isolating a target app if user chooses).
- No external LLM / paid API.
- No microservices.
