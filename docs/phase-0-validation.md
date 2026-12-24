# Phase 0 Validation

## Automated checks
- `backend`: `pytest -q` (config, redaction, logging, DB, API/SSE/broker)
- `backend`: `ruff check src tests`
- `runner`: `npm test` (JSON contract + malformed/oversized input)
- `runner`: `npm run check` (TypeScript)
- `dashboard`: `npm run build`

## Manual smoke
1. Start backend on 8100 with `ATA_DATA_DIR=./data` (default bind `127.0.0.1`).
2. Confirm `GET /api/health` returns `{status:"ok"}`.
3. Open dashboard on 3100, navigate to Live System Logs.
4. Confirm `/api/logs/emit` returns 404 unless `ATA_ENABLE_DEV_LOG_EMIT=true`.
5. When dev emit is enabled, POST `/api/logs/emit` with a payload containing `password`; confirm UI shows event and `data/logs/system/app.jsonl` contains `[REDACTED]` but not the secret.
6. Confirm ports 80/3000/4000/6379/8001/27017 remain owned by Saher (no bind attempts).

## Expected result
- All automated tests/checks pass.
- SSE stream connects and displays emitted events.
- No secret values appear in file/stream.
- Dev emit endpoint is disabled by default.
