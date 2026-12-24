# Autonomous Testing Assistant (ATA)

Local-first developer assistant for evidence-guided testing and defect localization (Mini Project II). **Phase 0 foundation only** — no project analysis/execution yet.

## Approved decisions (Phase 0)
- SSE for live log streaming.
- Static source analysis first; instrumentation = future optional research mode.
- Evaluation: seeded defects + real MERN defects.
- Correction suggestions: report-only patch previews (no auto-apply in v1).
- Attach to already-running apps by default; app startup management opt-in.
- JS + TS supported from day one.
- Python stdlib `sqlite3` + small repository layer.
- Separate Node.js runner package with JSON stdio contract.
- Default ports: dashboard `3100`, API `8100` (configurable). Never bind Saher ports (80,3000,4000,6379,8001,27017).
- Synthetic test credentials only; never copy/expose connected-project secrets.

## Repo structure
- `backend/` — FastAPI (Python), config, structlog, sqlite, SSE logs.
- `dashboard/` — Next.js + React + TS + Tailwind dashboard shell.
- `runner/` — Node/TS runner (JSON contract skeleton).
- `docs/` — planning/architecture/research docs.
- `data/` — local runtime data (gitignored).

## Run (local)

### Backend
```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ATA_API_PORT=8100 ATA_DASHBOARD_PORT=3100 ATA_DATA_DIR=../data python -m ata.main
```
Health: `http://127.0.0.1:8100/api/health`  
SSE logs: `http://127.0.0.1:8100/api/logs/stream`

### Dashboard
```bash
cd dashboard
npm install
NEXT_PUBLIC_API_BASE=http://127.0.0.1:8100 npm run dev -- -p 3100
```
Open `http://127.0.0.1:3100`.

### Dev-only log emit (disabled by default)
Enable only for local validation:
```bash
ATA_ENABLE_DEV_LOG_EMIT=true ... python -m ata.main
curl -s http://127.0.0.1:8100/api/logs/emit \
  -H 'content-type: application/json' \
  -d '{"message":"hello","component":"demo","correlation_id":"c1","payload":{"password":"should-not-appear"}}'
```
The `password` value is redacted in logs/stream. The endpoint returns 404 when disabled.

## Tests
```bash
cd backend && . .venv/bin/activate && pytest -q
cd backend && . .venv/bin/activate && ruff check src tests
cd runner && npm install && npm test && npm run check
cd dashboard && npm install && npm run build
```

## Safety
- No secrets/env values logged or stored.
- Local-first; no external LLM.
- Default API bind is loopback (`127.0.0.1`); external bind requires explicit opt-in.
- Does not disturb Saher ports/apps.
