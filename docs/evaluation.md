# Phase 5 — Seeded-defect evaluation

This document describes the implemented evaluation harness, its fixture set, baseline
definitions, metrics, and how to reproduce the results. It reflects what is actually
implemented in `backend/src/ata/evaluation/` and `backend/tests/evaluation/`.

## Quick start

Prerequisites: backend venv installed (`backend/.venv`), Node.js available on `PATH`
for `verify_isolation`, `bwrap`, and Playwright browsers under
`data/playwright-browsers/`. All execution happens in a local bubblewrap sandbox on
loopback ephemeral ports with no external services.

```bash
backend/.venv/bin/python scripts/run_evaluation.py --repeats 3 --output data/evaluation
```

Options:

- `--repeats N` — repetitions per (defect, baseline), default 3 (documented minimum `R >= 3`).
- `--defects D01,D04` — subset of defect IDs.
- `--baselines B0,B5` — subset of baseline IDs.
- `--experiment-id ID` — explicit bundle ID (by default a UTC timestamp plus short random suffix).
- `--ground-truth PATH` — alternate manifest (must satisfy the same schema and validation rules).

Each invocation creates a fresh bundle at `data/evaluation/<experiment_id>/`. Reusing an
existing `--experiment-id` is refused so prior bundles are never overwritten or mutated.
Individual runs are appended to `runs.jsonl` as
they complete; if a run is interrupted, its last line remains as an explicit partial
record, and the final aggregation is written only after all runs finish.

### Bundle contents

| File | Purpose |
| --- | --- |
| `manifest.json` | Experiment ID, fixture ID, ground-truth SHA-256, ground truth, baseline definitions, environment, seed, variant digests, clean-base regression result |
| `runs.jsonl` | One record per (defect, baseline, repeat): status, execution ID, tests, evidence-derived predictions, metrics, timings |
| `aggregated.json` | Per-baseline mean/variance/std across repeats, per-defect rates, overall rates |
| `results.csv` | Individual-run table (all metrics and configuration) |
| `baseline_summary.csv` | Aggregated per-baseline mean/variance/std plus cross-repeat `reproduction_rate` |
| `defect_breakdown.csv` | Per-baseline, per-defect detection/Top-1/Top-3/MRR/time/incomplete rates |
| `tables.md` | Human-readable results tables |
| `research_inputs.md` | Methodology, setup, measured values, limitations, threats to validity |
| `research_graphs.json` | Machine-readable series for plotting graphs |

## Fixture set and ground truth

- Base fixture: `backend/tests/evaluation/base/` — a self-contained MERN-shaped app
  (Node HTTP server with Express-like route table, React `<Route>` declarations,
  static browser client, `node:test` API/DOM tests, `package.json` declaring
  express/react/react-dom/jest for adapter detection, `.env.example` with key names
  only). No external database, npm install, or network service is required.
- Ground truth: `backend/tests/evaluation/ground_truth.json` (`schema_version: 1`)
  defines 12 seeded defects `D01`–`D12` spanning `wrong_condition`,
  `missing_validation`, `bad_route_mapping`, `uncaught_exception`,
  `missing_authorization_check`, and `ui_handler_error`. For each defect it records
  the exact source patch, the primary defective `(file, symbol)`, plausible nearby
  locations (analysis only), defect category/severity, and canonical expected failing
  test IDs.
- `load_ground_truth()` validates schema, base path, at least 10 defects, unique IDs,
  unique patch anchors, primary plausible location, and known canonical tests.
- For every (defect, repeat), `materialize_variant()` copies the clean base to an
  isolated directory under `data/evaluation/_variants/<experiment_id>/` and applies
  exactly one patch. `verify_variant_clean()` asserts that only the declared file
  changed and that no ground-truth label or defect name appears in the variant.
  Ground truth lives outside all materialized variant trees and is never passed to
  project analysis, test generation, evidence collection, or localization.

| ID | Category | File | Symbol | Expected failing tests |
| --- | --- | --- | --- | --- |
| D01 | wrong_condition | `server/routes/users.js` | `getUser` | `proj_tests_users_test_js` |
| D02 | missing_validation | `server/routes/users.js` | `createUser` | `proj_tests_users_test_js` |
| D03 | bad_route_mapping | `server/routes/projects.js` | `mountProjectRoutes` | `proj_tests_projects_test_js` |
| D04 | uncaught_exception | `server/routes/users.js` | `updateUser` | `proj_tests_users_test_js` |
| D05 | ui_handler_error | `public/client-app.js` | `renderUsers` | `proj_tests_client_test_js`, browser flows |
| D06 | missing_authorization_check | `server/routes/projects.js` | `deleteProject` | `proj_tests_projects_test_js` |
| D07 | missing_validation | `server/routes/projects.js` | `createProject` | `proj_tests_projects_test_js` |
| D08 | ui_handler_error | `public/client-app.js` | `renderProjects` | `proj_tests_client_test_js`, browser flows |
| D09 | wrong_condition | `server/routes/users.js` | `deleteUser` | `proj_tests_users_test_js` |
| D10 | wrong_condition | `server/routes/projects.js` | `listProjects` | `proj_tests_projects_test_js` |
| D11 | uncaught_exception | `server/app.js` | `dispatch` | `proj_tests_users_test_js` |
| D12 | ui_handler_error | `public/client-app.js` | `boot` | `proj_tests_client_test_js`, browser flows |

## Baselines actually implemented

Definitions follow `docs/research-evaluation.md` and `docs/analysis-and-inference.md`
(`WEIGHTS` unchanged, `ALPHA_DEFAULT = 0.5`). All baselines run against the real
Phase 1–4 pipeline (analysis → sandbox execution → evidence → correlation →
localization); only the test suite and the evidence/scoring allowed for ranking differ.

| ID | Name | Test suite | Evidence scope | Scoring |
| --- | --- | --- | --- | --- |
| B0 | Existing project tests only | `existing` | correlated browser/API/backend | `0.5*Ochiai_norm + 0.5*Evidence` (`B5_combined`) |
| B1 | Browser-only evidence | `full` | browser evidence only | `0.7*console_link + 0.3*network_api_link` |
| B2 | Stack trace / runtime only | `full` | stack/runtime only | `0.75*stack_signal + 0.25*runtime_exception` |
| B3 | SBFL Ochiai only | `full` | test implication only | `failed(s)/sqrt(total_failed*(failed(s)+passed(s)))` |
| B4 | Source-informed tests only + single evidence source (B2) | `source_informed` | stack/runtime only | `0.75*stack_signal + 0.25*runtime_exception` |
| B5 | Combined full approach | `full` | correlated browser/API/backend | `0.5*Ochiai_norm + 0.5*Evidence` (`B5_combined`) |

Rulings on baseline ambiguities in the source documents:

- B0 uses the combined scoring function over the evidence from its existing-tests-only
  execution so that B0 vs B5 isolates the test-generation contribution.
- B4 uses the documented "B1 or B2" single evidence source option, choosing B2
  (stack/runtime); B1 already isolates browser evidence in full-suite mode.
- Ranking excludes zero-score candidates, candidates with no failure-linked evidence,
  and static-only route associations. An unverified localization is never counted as
  a successful prediction.

`build_tests()` derives canonical test IDs solely from the analysis snapshot:
`proj_<test rel path>` for discovered project tests, `api_<method>_<path>` for
API probes, and `browser_<path>` for browser flows. Server commands use a free
loopback port outside `SAHER_OCCUPIED_PORTS` and the API/dashboard ports.

## Metrics and interpretation

`score_run()` computes for each run:

- **Detection**: 1 iff at least one expected failing test actually failed.
- **Reproduction rate** (aggregate): defects reproducibly failing across all repeats /
  detected defects, per `docs/research-evaluation.md`.
- **Top-1/Top-3/Top-5 symbol and file accuracy**, **Precision@k / Recall@k** at both
  granularities, **plausible Top-k**, **first rank**, **MRR** and **file MRR**.
- **Workflow/surface coverage** (tests executed out of 16 canonical test IDs,
  discovered surfaces) and **evidence completeness checklist %** (9 checks including
  stdout/stderr, browser evidence, HTTP exchange, backend runtime event, parsed
  stack frames, recorded test results, localization status, clean-base regression).
- **Runtime and overhead**: wall time, analysis time, execution time, localization
  time, peak child RSS (`RUSAGE_CHILDREN`), artifact bytes.
- **Regression verification**: clean-base execution passes and reports
  `original_project_unchanged = true`.

`aggregate_runs()` reports mean, population variance, and standard deviation per
metric per baseline across complete defect × repeat runs (`status = ok`), plus
per-defect rates, reproduction rate, and incomplete-run counts. Incomplete runs are
never averaged in as zero-scored failures.

Match rules (defined in `ground_truth.json`):

1. Exact `(file, symbol)` match against the primary defective symbol is required for
   Top-1/Top-3/Top-5, MRR, and Precision/Recall credit.
2. File-level matches and plausible nearby locations are reported separately and are
   never counted as exact successes.
3. Localization credit requires verified detection (`detected = true`); an
   unverified or unlinked prediction scores 0.

## Known limitations and threats to validity

- The fixture is a small, synthetic MERN-shaped prototype with 12 seeded defects;
  results do not generalize to production defects or other stacks (construct and
  external validity).
- Without code coverage instrumentation, Ochiai/test-implication SBFL cannot
  localize logic defects that fail assertions without in-project stack frames. Such
  defects can be detected while producing no verified symbol-level prediction;
  detection and localization are therefore reported separately.
- Stack-trace and browser-console availability varies by defect, so B1 and B2/B4
  are structurally blind to defects outside their evidence scope.
- Source-informed test generation is best-effort static surface discovery, not
  exhaustive workflow coverage. B4's API/browser probes do not exercise every
  project-test scenario, so detection can be lower than full-suite baselines.
- Timings and peak RSS are host-specific (pinned local toolchain, bubblewrap
  startup, browser launch); absolute timings are not comparable across machines.
- Symbol IDs are per-analysis UUIDs; reproducibility is defined on verdicts,
  scores, ranks, file/symbol locations, and fixture digests, not raw IDs.
- No automatic source-code correction is implemented; output is report-only.
