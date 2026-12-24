# Source Analysis & Inference Pipeline

## Principles

- **Explainable & reproducible**: deterministic rules/formulas; every score shows components and evidence links.
- **Stack-independent method**: pipeline operates on normalized models (`SourceIndex`, `SurfaceMap`, `Evidence`, `Finding`); only adapters/parsers are stack-specific.
- **Separate capabilities**: detection (found failure), reproduction (re-run consistent), localization (ranked suspects), explanation (human-readable cause chain).

## 1. Source analysis (Tree-sitter)

**Input:** project root (or disposable workspace snapshot), adapter profile.

**Steps**
1. Enumerate source files (respect ignore: `node_modules`, build dirs, `.git`; configurable). Record hash/LOC.
2. Parse JS/TS/TSX/JSX with Tree-sitter grammars. Extract symbols:
   - functions/methods/arrow functions/classes/components
   - exports/imports (module graph edges)
   - call sites (caller -> callee name/location, best-effort resolution)
   - Express/Koa-style route registrations (`app.get/post/...`, `router.*`) -> handler symbol + HTTP method + path
   - React Router routes/pages/components (MERN)
   - API client calls (`fetch`/`axios`) with URL/method literals when statically visible
3. Build `SourceIndex`: file/symbol tables + import/call edges + route map + API-surface map.
4. Persist index snapshot (profile_id) for reproducibility; store parse errors as evidence (non-fatal).

**Output:** `SourceIndex`, `SurfaceMap` (routes/pages/endpoints/forms/auth flows) with source locations.

## 2. Test discovery & recommendation (source-informed)

**Existing tests:** detect frameworks (jest/vitest/mocha/playwright/cypress by config/package.json) and enumerate test files/cases.

**Recommended common cases (rule-based, explainable):** generated from SurfaceMap, not from LLM.
- Auth surfaces: valid login, invalid creds, missing token/401, expired/forbidden (only when safe synthetic auth available).
- CRUD endpoints: happy path, missing required field/validation, not-found, duplicate/conflict.
- Forms/pages: render, required-field validation, submit success/failure, navigation.
- API robustness: bad method, malformed payload, 5xx/error-path.
- Regression: any previously failing case.

Each recommendation carries `rationale` (rule id + triggering surface + source ref). User selects; no auto-mutation.

## 3. Test execution & evidence capture

Per execution (isolated workspace):
- **Browser (Playwright/Node runner):** steps/traces/screenshots/HAR; capture console errors, page errors, request failures, 4xx/5xx responses.
- **API (httpx/Python):** send request, capture status/headers/body (redacted)/timing/schema mismatches.
- **Project tests:** run existing command; capture stdout/stderr/exit/JUnit/JSON if available.
- **Backend runtime:** capture server stdout/stderr; collect stack traces/exception lines; optionally Node `--enable-source-maps` / source-map support when project uses it (configured by adapter, no source patching by default).

All evidence normalized with timestamps, execution/test/correlation IDs, and raw artifact refs.

## 4. Evidence normalization model (common)

`Evidence { type, severity, timestamp, execution_id, test_id?, correlation_id, message, stack_frames?[{file,line,col,function}], http?{method,url,status}, console?{level,text}, artifact_path?, source_location?, tags[] }`

Redaction applied before persistence/stream. Stack frames parsed from JS/Node/Playwright formats into common frame list.

## 5. Correlation

Deterministic linking rules (each produces a link with confidence/explanation):

1. **Stack-trace -> source symbol**: parse frame file/line -> map to workspace/source file -> nearest enclosing symbol in SourceIndex. Confidence high when file+line match.
2. **HTTP failure -> endpoint handler**: match request method+path to SurfaceMap route -> handler symbol/source. Confidence high (direct) / medium (pattern match).
3. **Browser console/page error -> source**: use stack frames / source-mapped location.
4. **Network 4xx/5xx in browser -> API endpoint**: tie browser request to API evidence and handler.
5. **Test assertion failure -> test case -> covered surface**: from test metadata/spec.
6. **Backend exception -> handler/callee chain**: deepest in-project frame ranked above framework frames.

Produces `CorrelatedFinding` (failure + linked evidence + candidate symbols/files).

## 6. Fault localization (explainable)

### 6.1 Spectrum-Based Fault Localization (Ochiai) — when coverage/participation available

For each candidate source element `s` (function/file/line granularity configurable):
- `failed(s)` = # failing tests that cover/implicate `s`
- `passed(s)` = # passing tests that cover/implicate `s`
- `total_failed` = # failing tests

`Ochiai(s) = failed(s) / sqrt(total_failed * (failed(s) + passed(s)))`  (0 if denom 0)

Coverage/participation sources (best-effort, no mandatory instrumentation of target source):
- stack-frame presence in failing test => implicated; absence in passing => not implicated (evidence-based participation)
- project test coverage report if already produced (Istanbul/V8/nyc JSON) parsed optionally
- optional future instrumented-copy mode (explicitly flagged; Phase >1) — recorded as experiment condition

### 6.2 Evidence-weighted score (always available)

`E(s) = w_stack * stack_signal + w_handler * handler_match + w_runtime * runtime_exception + w_network * api_failure_link + w_console * console_link + w_freq * failure_frequency`

- weights fixed, versioned in config (default documented); all components 0..1; normalized.
- `stack_signal` = 1.0 for top in-project frame, decays down stack.
- `handler_match` = 1.0 exact route->handler map.
- others from correlated evidence counts/confidence.

### 6.3 Combined (research condition)

`Combined(s) = alpha * Ochiai_norm(s) + (1-alpha) * E(s)` when Ochiai available; else `E(s)`. `alpha` fixed per experiment (reported). This is the “evidence-guided” condition.

### 6.4 Output (ranked suspects)

For each suspect: `rank, score, score_components{ochiai,evidence,combined}, file, line_range, symbol, explanation` (why ranked: “top stack frame in failing test T; handler for POST /api/x; 2 console errors”), `evidence_links[]`, `confidence`.

Ties broken by: higher stack_signal, then more failing tests, then shallower frame.

## 7. Explanation generation (deterministic)

Template/rule-based, no LLM:
- what failed (test + symptom)
- where observed (browser/API/backend)
- likely location (file:line symbol) and why (components)
- next investigation steps (open trace/screenshot, inspect handler, reproduce command)

## 8. Regression tracking

Store execution outcomes per test case/signature; compare latest vs baseline/prior: `new_fail`, `fixed`, `persistent`, `flaky_candidate` (status flip >1 across N runs).

## 9. Reproducibility

- Snapshot: project commit hash (if git), profile_id, source index hash, test spec, config (redacted), tool versions.
- Deterministic scorer given same inputs; store score components.
- Artifact bundle exportable per execution.
