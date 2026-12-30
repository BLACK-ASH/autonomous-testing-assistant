# Local Security Model (Phase 6)

ATA runs as a local-first service bound to loopback (`127.0.0.1` by default; `localhost`/`::1` also accepted).
There is no remote user directory and no account system. The trust boundary is the local loopback host plus
the dashboard origin.

## Trust boundaries

| Boundary | Enforcement |
| --- | --- |
| Network interface | `Settings.api_host` defaults to `127.0.0.1`; non-loopback requires explicit `ATA_ALLOW_EXTERNAL_BIND=true` and still blocks Saher ports. |
| `Host` header | Every HTTP request must have a loopback host (`127.0.0.1`, `localhost`, `::1`) or the in-process `testserver` used by FastAPI's `TestClient`. Other hosts are rejected with `403` to stop DNS rebinding. |
| `Origin` header | When present, must match a loopback origin on `api_port` or `dashboard_port` (http/https, IPv4/localhost/IPv6 literal); otherwise `403`. CORS allows only these origins with credentials. |
| API access | All `/api/*` routes except `/api/health` and `/api/auth/session` require the local token. State-changing requests and sensitive reads (logs stream, reports, history, errors, settings, artifacts) are covered. |
| Project filesystem | Paths must resolve under `ATA_ALLOWED_PROJECT_ROOTS`; ATA-owned runs/reports stay under `data_dir`. Symlinks escaping those roots are refused. |
| Sandbox | Test execution runs in `bwrap` with a copied workspace; the original project is hash-verified before/after. |

## Token bootstrap

- `ATA_API_TOKEN` (environment variable, preferred for operators) sets the local token; it is never written to `settings.json`, logs, events, or reports.
- Otherwise a random token is generated on first startup and persisted in `<data_dir>/.local_token` with mode `0600`.
- The dashboard calls `GET /api/auth/session`, which sets an `HttpOnly; SameSite=Strict; Path=/` cookie (`ata_session`). The response body contains only `{"authenticated": true}` and never the token.
- API clients may instead send `X-ATA-Token: <token>` or `Authorization: Bearer <token>`. Token comparison uses constant-time `hmac.compare_digest`.
- CORS preflight (`OPTIONS`) from allowed origins is answered before the auth check; invalid origins are blocked.

The `/api/health` endpoint is unauthenticated for local readiness probes and exposes no project data.
