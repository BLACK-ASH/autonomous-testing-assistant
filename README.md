# Autonomous Testing Assistant (ATA)

Local-first developer assistant for evidence-guided testing and defect localization
(Mini Project II). Implements Phases 0–5: static MERN/JS/TS analysis, source-informed
test recommendations, bubblewrap-isolated execution with redacted evidence,
deterministic evidence/SBFL fault localization, history/regression/reports/settings API
and dashboard, plus a controlled seeded-defect evaluation harness (B0–B5).

**Scope boundary:** report-only fault localization and evaluation. There is no
automatic source-code correction, no external LLM, and no execution against Saher
ports or connected user projects during evaluation.

## Approved decisions
- SSE for live log streaming.
- Static source analysis first; instrumentation = future optional research mode.
- Evaluation: seeded defects (implemented in Phase 5); real MERN defects remain future work.
- Correction suggestions: report-only patch previews (no auto-apply in v1).
- Attach to already-running apps by default; app startup management opt-in for tests.
- JS + TS supported from day one.
- Python stdlib `sqlite3` + small repository layer.
- Separate Node.js runner package with JSON stdio contract.
- Default ports: dashboard `3100`, API `8100` (configurable). Never bind Saher ports (80,3000,4000,6379,8001,27017).
- Synthetic test credentials only; never copy/expose connected-project secrets.

## Repo structure
- `backend/` — FastAPI (Python), config, structlog, sqlite, SSE logs, analysis,
  execution isolation, evidence/correlation/localization, evaluation package.
- `dashboard/` — Next.js + React + TS + Tailwind dashboard (14 static pages).
- `runner/` — Node/TS Playwright browser runner (JSON stdio contract).
- `docs/` — architecture, research, and evaluation documentation.
- `scripts/run_evaluation.py` — reproducible B0–B5 seeded-defect experiment runner.
- `backend/tests/evaluation/` — clean MERN-shaped fixture base and ground-truth manifest.
- `data/` — local runtime data and generated evaluation bundles (gitignored).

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

### Seeded-defect evaluation (Phase 5)
Requires `bwrap`, Node.js on `PATH`, and local Playwright browsers under
`data/playwright-browsers/`. Generates a fresh bundle in `data/evaluation/<experiment_id>/`.

```bash
backend/.venv/bin/python scripts/run_evaluation.py --repeats 3 --output data/evaluation
```

See `docs/evaluation.md` for fixture inventory, ground truth, B0–B5 definitions,
metrics, result interpretation, and limitations.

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
cd runner && npm install && npm test && npm run check && npm run build
cd dashboard && npm install && npm run build
```

## Safety
- No secrets/env values logged or stored; redaction is applied before persist, stream, and export.
- Local-first; no external LLM; evaluation fixtures use synthetic data and loopback-only ephemeral ports.
- Bubblewrap-isolated disposable workspaces; connected project originals are verified unchanged.
- Default API bind is loopback (`127.0.0.1`); external bind requires explicit opt-in.
- Does not disturb Saher ports/apps.
