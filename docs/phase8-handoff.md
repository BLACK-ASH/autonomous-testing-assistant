# Phase 8 Handoff — Executable Test Generation

Branch: `feat/phase-8-executable-test-generation` (from `dev` at Phase 7 merge `33696c2`).
Status: implementation and validation complete; merged into `dev` with `--no-ff`. Do **not** start Phase 9 without review.

## Discovery notes

- No `AGENTS.md` and no Phase 7 handoff report were present in the repository or `/home/ashif`. The authoritative Phase 7 state is merge commit `33696c2` plus `docs/adapter-contract.md` (`ADAPTER_CONTRACT_VERSION = 1.0.0`).
- `/tmp/ata-demo-mern` did not exist. A controlled temporary MERN fixture was created outside the repository at `/tmp/ata-demo-mern` by copying `backend/tests/evaluation/base`; eight defect variants were materialized into `/tmp/opencode/ata-variants/D01..D08`. No target application source inside the repository was modified.
- Port selection uses ephemeral `socket.bind(("127.0.0.1", 0))` plus `settings.blocked_ports` only. No `SAHER_OCCUPIED_PORTS` or hardcoded `{8100, 3100}` port lists were added to Phase 8 code or evaluation scripts; runner v0.2 also dropped its copied hardcoded blocked-port set (loopback isolation is enforced by bwrap).

## Architecture

1. **Versioned spec model** — `backend/src/ata/generation/spec.py` (`GENERATED_SPEC_VERSION = "1.0.0"`): `GeneratedTestSpec` carries `schema_version`, canonical `spec_id` (`gt_` + sha256 of canonical generation inputs/steps/assertions, independent of profile IDs, UUIDs or timestamps), `generation` (`T0`/`T1`/`T2`), `kind` (`api_step_test`/`browser_step_test`), `target_surface`, `inputs`, closed-vocabulary `steps` (`http_request`, `browser_open`, `browser_wait`), `assertions` (8 types), `provenance`, `limits`, `oracle()`, `validation_status`, `validation_reasons`.
2. **Additive persistence** — `SCHEMA_VERSION = 7` (`backend/src/ata/core/db/schema.py`) adds `generated_test_specs` and `test_suite_runs`; `backend/src/ata/generation/repository.py` handles spec replacement, status updates and workflow runs.
3. **Strategies** — `backend/src/ata/generation/strategies.py` reads only indexed source files via `iter_source_files` (symlink-escape checked):
   - **T0 (surface-based API)**: concrete API surfaces → status 200 + JSON content type.
   - **T1 (contract/behavior-based)**: REST status contracts (unknown-id GET/DELETE/PUT 404, empty/malformed POST 400) and client route smoke specs (0 console/page errors).
   - **T2 (source-informed)**: static handler facts (`res.json(status, {key...})`, required body fields, auth header checks, query param filters, seed arrays, `fetch()` paths, DOM roots and render fields) → seeded GET/PUT/DELETE/POST/query assertions and DOM `text_contains` browser specs.
   - SPA client routes are opened as `/#<route>` so the static server does not 404; generated test IDs remain stable across 3 repeated generation runs.
4. **Adapter-aware validation and gates** — `backend/src/ata/generation/validation.py`: `adapter_validation` requires Phase 7 contract `1.0.0`, `discover_surfaces` + `discover_tests` capabilities and supported analysis; `oracle_gate` rejects empty/ambiguous oracles; `validate_generated_specs` enforces closed vocabulary, canonical IDs, duplicate-ID and content-fingerprint gates; `stability_gate` compares 3 deterministic generation runs.
5. **Test Suite API** — `backend/src/ata/api/routes/test_suite.py`: `/api/test-suite/generate`, `/specs`, `/specs/{spec_id}`, `/validate`, `/promote`, `/execute`, `/runs`. Promotion pre-marks all candidates `rejected`, executes each on a clean disposable harness in chunks bounded by `settings.max_inline_tests`, and marks only passing specs `promoted`; zero invalid specs can be promoted by a partial crash.
6. **Runner protocol v0.2** — `runner/src/protocol.ts` (`CONTRACT_VERSION = "0.2.0"`, `ata-runner/v0.2`, action `execute_spec`), `runner/src/spec.ts` structured step/assertion executor (HTTP via `fetch` with `AbortSignal.timeout` and manual redirects; browser via Playwright chromium with console/page/network listeners, HAR, trace, screenshot, `eventsFile`), bounded by `MAX_STEPS = 12`, `MAX_ASSERTIONS = 24`, `MAX_BODY_BYTES = 16 KB`, `MAX_TIMEOUT_MS = 30 s`, `MAX_RESPONSE_BYTES = 64 KB`. `ata-runner/v0` `browser_test` remains backwards compatible.
7. **Backend execution integration** — `executions.py` accepts `kind = "generated_spec"` after `GeneratedTestSpec.from_dict` canonical validation and non-blocked loopback port check; `supervisor.py` dispatches protocol v0.2 `execute_spec` inside bwrap and ingests runner events/artifacts.
8. **Dashboard** — `/test-suite` page (`dashboard/src/app/test-suite/page.tsx`, `NAV_ITEMS`, `api.ts`): generate, validate, promote, execute, inspect steps/oracle/provenance/validation reasons, and follow execution/evidence links.

## Evaluation results (controlled fixture)

Harness: `verify_isolation` passed (`userns`, `clean_env`, `readonly_system`, `writable_artifacts`, `loopback`, `external_blocked`); all executions ran inside bwrap with a disposable workspace copy; `/tmp/ata-demo-mern` unchanged by execution (hash check).

| Metric | Result |
|---|---|
| Generated specs | 28 total (23 API, 5 browser); T0/T1/T2 all represented |
| Stable IDs across 3 repeated generation runs | yes (identical spec lists and IDs) |
| Adapter-aware validation | `adapter_ok = True`, 28 validated, 0 rejected |
| Clean-harness promotion | 28 promoted, 0 rejected; 28/28 pass fresh clean execution |
| Seeded defects detected (D01–D08) | **8/8** |
| Invalid specs promoted as confirmed defects | **0** |

Per-defect detection (generated or existing project tests):

| Defect | Name | Detected | Failing generated spec IDs (sample) |
|---|---|---|---|
| D01 | wrong_user_condition | yes | `gt_7e2e03c5df408ec7`, `gt_7f99f919dba22064` |
| D02 | missing_user_validation | yes | `gt_97eedd5284527378` |
| D03 | bad_project_route_mapping | yes | `gt_4ea2ba8e299dca82`, `gt_fa26598570419d28` |
| D04 | uncaught_user_exception | yes | `gt_f424ee453e7ef975` |
| D05 | ui_user_render_error | yes | `gt_87e8eeb9ef775419`, `gt_a25f95698a489261`, `gt_af50a7699b5bf54d` |
| D06 | missing_authorization_check | yes | `gt_c6737674e0fb30f5` |
| D07 | missing_project_validation | yes | `gt_82d491177427257f`, `gt_c1795dbc51aed789` |
| D08 | ui_project_render_error | yes | `gt_87e8eeb9ef775419`, `gt_a25f95698a489261`, `gt_af50a7699b5bf54d` |

## Security and root-cause fix

- No generated code or shell execution: steps and assertions are closed-vocabulary data executed by the reviewed runner; supervisor still applies resource limits and bwrap isolation; adapter contract and runtime-binding checks remain unchanged.
- Fixed a pre-existing redaction bug in `backend/src/ata/core/logging/redaction.py`: shared object identity across sibling dict/list values was falsely reported as `<circular>` during `redact_event_dict`. This had broken multi-test jobs sharing a `server` config dict (only the first test received the real server command). Each sibling now gets a copy of the ancestor `seen` set, preserving true cycle detection while keeping redaction guarantees intact.
- Existing secret redaction still scrubs synthetic `x-api-token` / `x-legacy-token` values in API responses (`[REDACTED]`). Dashboard/test-suite execution reads canonical unredacted specs from the database, so redaction does not weaken or break execution.

## Validation

- `backend`: `pytest -q` → **206 passed** (all Phase 0–7 tests plus 11 new Phase 8 tests); `ruff check` clean on all Phase 8 files.
- `runner`: `npm run check && npm test` → TypeScript clean, **16 passed**.
- `dashboard`: `npx tsc --noEmit` clean; `npm run build` succeeded (15 static pages, including `/test-suite`).
- Full evaluation script: `/tmp/opencode/ata_phase8_eval.py` (outside repo), results `/tmp/opencode/phase8-eval-results.json`.

## Commits on `feat/phase-8-executable-test-generation`

- `5a47fb8` feat(generation): versioned test spec model and T0/T1/T2 strategies
- `c940035` feat(runner): protocol v0.2 structured spec executor
- `e6c9492` feat(test-suite): adapter-aware generation API, runner v0.2 dispatch and redaction sibling fix
- `95c1d0f` test(generation): deterministic spec, validation gate and test-suite API coverage
- `f03fbcf` feat(dashboard): Test Suite workflow for generated specs and evidence

Merge status: feature branch merged into `dev` with `--no-ff`; `dev` revalidated and both branches pushed normally. `main` untouched; no force-push.

## Remaining limitations

- T2 source inspection is intentionally regex/static over indexed files; it handles the MERN-shaped fixture and simple REST handlers but does not infer complex frameworks, SQL/ORM contracts or dynamic client routing. Unsupported project capabilities remain disabled by the Phase 7 adapter contract.
- Generated specs are only promoted after passing the clean-harness oracle; if a target's clean baseline is broken or its start script is not `node <entry>` / MERN manifest `start_command`, promotion will reject specs rather than guess.
- API responses redact synthetic auth header values in returned spec JSON; clients that want to re-submit a spec verbatim must use the test-suite endpoints (which read canonical DB rows) rather than round-tripping redacted `steps[].headers`.
