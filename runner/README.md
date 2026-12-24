# ATA Runner (Node/TS)

Separate runner package for Playwright/MERN integration helpers.

## JSON contract (Phase 0)

Transport: newline-delimited JSON over stdio (one request/response per line) or:

```sh
node --import tsx src/index.ts --request-json '{"id":"1","action":"ping"}'
```

Request:
```json
{ "id": "string", "action": "string", "payload": {} }
```

Response:
```json
{ "id": "string", "ok": true, "result": {} }
```
Error:
```json
{ "id": "string", "ok": false, "error": { "code": "STRING", "message": "..." } }
```

Rules:
- No secrets in payloads/results; only key names/metadata.
- IDs are caller-provided correlation IDs (`1..128` chars).
- Actions are allowlisted; unknown actions return `UNKNOWN_ACTION`.
- Invalid/malformed/oversized input returns structured error JSON; stdout remains protocol JSON only.
- Max payload: 64KB. Max NDJSON line: 256KB.

Phase 0 actions: `ping`, `contract`.
