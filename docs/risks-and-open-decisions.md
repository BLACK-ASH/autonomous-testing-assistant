# Risks and Unresolved Decisions

## Unresolved decisions (need confirmation; do not assume)

1. **Plan storage location vs Plan mode:** You asked to save docs under `.../docs/` in the repo. Plan mode allows writes only under `/home/ashif/.opencode/plan`. I saved this pack there. **Decision needed:** copy to `docs/` after you approve (requires switching out of Plan mode / explicit instruction), or keep in `.opencode/plan`.
2. **Live transport:** SSE (recommended, simple one-way) vs WebSockets (bidirectional). Both satisfy “live streaming”; SSE is lighter. Which do you prefer?
3. **Source access for “source-informed”:** static analysis only (safe, no code touch) vs also optional instrumented *copy* for coverage (enables true SBFL line coverage but adds complexity). Recommend: static + evidence-based participation in Phase 3; optional coverage-instrumented copy as explicit research mode later.
4. **Defect ground truth for evaluation:** seeded defects only, real open-source MERN defects only, or both? (Affects validity and effort.)
5. **Correction suggestions format:** report-only text/patch preview (recommended, meets constraint) — confirm no “apply” button even with approval in v1.
6. **Target project execution model:** run against project’s own dev server (user starts it) vs ATA starts it via adapter command in isolated workspace. Recommend: support both; default “attach to running URL” for safety, “managed start” opt-in.
7. **MERN scope detail:** JS-only or JS+TS from day one? (User listed TS; Tree-sitter supports both — recommend JS+TS.)
8. **Database/ORM layer:** stdlib `sqlite3` + small repository layer (minimal) vs SQLModel/SQLAlchemy. Recommend stdlib/sqlite3 + Pydantic.
9. **Node runner packaging:** separate `runner/` package invoked by Python vs embedded scripts. Recommend separate `runner/` with clear JSON contract.
10. **“Common test cases” generation depth:** rule-based templates (explainable, safe) vs richer scripted flows. Recommend rule-based templates first.
11. **Auth/credentials for target apps:** how to provide test credentials safely (synthetic test users only?) without storing secrets.

## Technical risks & mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Stack-trace/source mapping imprecise (transpiled/bundled code) | Wrong localization | Prefer source maps when present; report confidence; fall back to file/symbol heuristics. |
| Tree-sitter route extraction misses dynamic patterns | Incomplete SurfaceMap | Best-effort + show “discovered/unknown” clearly; allow manual surface add. |
| Running target app needs DB/services (Mongo/Redis) | Hard to reproduce locally | Phase 1 supports “attach to running app”; managed start is opt-in; document prerequisites; never auto-install services. |
| SBFL needs coverage/participation data | Ochiai weak without it | Use evidence-based participation + optional coverage import; combine with evidence-weighted score (B5 works even without line coverage). |
| Flaky tests pollute localization | Noisy ranking | Repeat runs, mark flaky_candidate, weight by consistency. |
| Secret leakage via logs/artifacts | Security breach | Central redaction (denylist+patterns), record key names only, redact before persist/stream/export, tests. |
| Port conflicts with Saher | Breaks user env | Fixed denylist + probe-before-bind + configurable range. |
| Over-scoped dashboard/infra | Schedule risk | Strict phases; no microservices; SQLite; no Docker requirement. |
| Playwright/Node/Python glue brittleness | Integration failures | JSON-over-stdio contract, versioned schema, integration tests on fixtures. |
| Large artifacts/logs fill disk | Local nuisance | Size caps, rotation, retention settings, per-run cleanup command. |

## Assumptions (explicit, low-risk)

- Linux dev environment (confirmed). Python/Node available.
- Target MERN projects are local source folders the user points to.
- No external LLM; no paid services.
- Initial “backend evidence” comes from captured process output/stack traces; deep in-process instrumentation is optional later.
- Dashboard runs locally on an unused port (configurable, not Saher’s).

## Missing info that would refine Phase 1

- A sample MERN target project/repo to use as the first real fixture (besides tiny synthetic fixture).
- Preferred default dashboard/backend ports for ATA (e.g., 3100/8100) — must avoid Saher ports.
- Whether you want the plan copied into `docs/` now (I can provide the exact copy command for after approval; I cannot write to `docs/` in Plan mode).
