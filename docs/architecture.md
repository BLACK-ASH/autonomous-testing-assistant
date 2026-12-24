# Architecture (Phase 0 blueprint + overall)

## 1. Goal / research focus (source of truth)

Local developer productivity assistant for existing web apps (MERN first, stack-independent method). It discovers structure/tests, runs tests, captures browser/API/backend evidence, correlates evidence to source, ranks suspicious locations, and explains likely root causes.

**Research focus:** whether combining *source-informed test generation* and *correlated browser/API/backend runtime evidence* improves defect localization vs single-evidence/baseline techniques. Detection, reproduction, localization, and explanation are separate capabilities/metrics.

Hard constraints: no paid/external LLM; explainable/reproducible analysis; developer approves any code change; correction suggestions report-only; local-first; lightweight; no unnecessary microservices/infra; no secrets exposed to test execution; reproducible artifacts; do not disturb existing apps/ports (Saher uses 80,3000,4000,6379,8001,27017).

## 2. High-level shape (modular monolith, two processes)

```
[Browser Dashboard (Next.js/React/TS/Tailwind)]
        |  REST (commands/queries) + WS/SSE (live logs/progress)
        v
[Backend API & Orchestrator (FastAPI/Python, Pydantic)]
  |-- Project Registry / Config (SQLite)
  |-- Project Adapter layer  ---------> [Node/TS adapter helpers] (MERN)
  |-- Source Analysis (Tree-sitter JS/TS) 
  |-- Test Discovery & Recommendation (rule-based, explainable)
  |-- Execution Orchestrator
  |       |-- Playwright runner (Node/TS)  --> browser evidence
  |       |-- API test runner (Python httpx) --> API evidence
  |       |-- Project-test runner (npm test etc., isolated) --> test evidence
  |       |-- Backend log/trace collector (adapter-defined) --> backend evidence
  |-- Evidence Collector/Normalizer
  |-- Evidence Correlator + Fault Localizer (SBFL Ochiai + evidence-weighted, explainable)
  |-- Report/Export generator
  |-- Structured logging (structlog) + log store/stream
        |
        v
   [SQLite + local artifact store (runs/<id>/...)]
```

No microservices. Node/TS is used only where it is the natural tool (Playwright, MERN project integration/parsing assists). Python owns API, orchestration, analysis, scoring, storage, reporting. Dashboard is a separate Next.js app (dev server) talking to local FastAPI.

## 3. Module boundaries & responsibilities

| Module | Responsibility | Inputs | Outputs |
|---|---|---|---|
| `api` (FastAPI) | REST/WS endpoints, authN-none/local, request validation | UI/CLI calls | JSON responses, event streams |
| `core.config` | Local config, paths, port selection, secret redaction rules | env/config file | validated settings |
| `core.logging` | structlog setup, correlation/execution context, redaction, rotation | events | JSON log lines, DB log index |
| `projects.registry` | CRUD connected projects, metadata | user input | Project records |
| `adapters.base` | ProjectAdapter interface (stack-independent contract) | project path | capabilities/commands |
| `adapters.mern` | MERN discovery (package.json, routes, express routers, React routes, env keys *names only*) | repo | ProjectProfile |
| `analysis.source` | Tree-sitter parse JS/TS, symbol/index, route/API map, call/import graph | source files | SourceIndex |
| `analysis.discovery` | Discover existing tests (jest/vitest/mocha/playwright), routes/endpoints, UI pages | SourceIndex+files | TestInventory, SurfaceMap |
| `analysis.recommend` | Rule-based common test-case recommendations (auth, CRUD, validation, nav, error paths) | SurfaceMap | RecommendedTestCase[] (explainable rationale) |
| `execution.orchestrator` | Plan+run executions, assign IDs, isolate, timeouts, cancel | test plan | ExecutionRecord |
| `execution.playwright` | Run browser flows/tests, capture console/page errors, screenshots, traces, HAR/network | scenarios | BrowserEvidence |
| `execution.api` | Run API probes/tests via httpx | endpoints/cases | ApiEvidence |
| `execution.project_tests` | Run existing project tests in isolated workspace | command/profile | TestRunEvidence |
| `execution.backend` | Collect backend logs/stack traces (instrumented-run capture / log tail adapter) | run context | BackendEvidence |
| `evidence.store` | Normalize+persist evidence/artifacts, immutable per run | raw evidence | Evidence records |
| `correlation.engine` | Link evidence <-> source symbols (stack frames, route->handler, URL->endpoint, source map/locations) | Evidence+SourceIndex | CorrelatedFinding |
| `localization.scorer` | Suspiciousness ranking (Ochiai SBFL when coverage available + evidence-weighted heuristics) | CorrelatedFinding+coverage | RankedSuspect[] with explanation |
| `reporting` | Run/finding reports, export (JSON/HTML/CSV) | DB records | report artifacts |
| `dashboard` (Next.js) | UI pages, live log/evidence views | API/WS | interactive UI |

## 4. ProjectAdapter interface (stack-independent)

```python
class ProjectAdapter(Protocol):
    id: str  # e.g. "mern"
    def detect(self, root: Path) -> DetectionResult: ...
    def profile(self, root: Path) -> ProjectProfile: ...  # frameworks, services, ports, commands, env keys(names)
    def discover_surfaces(self, root: Path, index: SourceIndex) -> SurfaceMap: ... # routes/pages/api endpoints
    def discover_tests(self, root: Path) -> TestInventory: ...
    def run_command(self, kind: "install"|"test"|"lint"|"start", ctx: RunContext) -> CommandSpec: ...
    def collect_backend_signals(self, ctx: RunContext) -> BackendSignalSpec: ... # log paths/command hooks
```
MERN adapter implements this; future adapters (Django, Rails, etc.) plug in without changing core pipeline. Core only depends on the interface + normalized `ProjectProfile/SurfaceMap/Evidence` models.

## 5. Data flow (end-to-end)

1. **Connect**: user adds project path -> adapter.detect/profile -> store Project + Profile (secrets redacted: record env key names only).
2. **Analyze**: Tree-sitter indexes JS/TS files -> SourceIndex (files, symbols, imports/calls, route handlers). Adapter maps surfaces/tests -> SurfaceMap/TestInventory. Recommendations generated (rule-based) with rationale.
3. **Plan**: user selects recommended/existing tests; orchestrator creates Execution(plan) with correlation/execution IDs.
4. **Execute (isolated)**: orchestrator materializes a run workspace (git worktree/clean copy, no `.env` secrets copied by default; only safe synthetic env). Runs Playwright/API/project tests; captures console/network/HAR/screenshots/traces, HTTP req/resp metadata, test results, backend stdout/stderr/exception traces.
5. **Normalize**: raw artifacts -> Evidence records (typed, timestamped, source-located when possible).
6. **Correlate**: stack frames + route/handler mapping + URL->endpoint mapping + source index -> link failures to candidate symbols/files/lines. Build per-test pass/fail + covered-suspect matrix when coverage available.
7. **Localize**: compute Ochiai (and evidence-weighted score) per candidate; produce RankedSuspect with explanation + supporting evidence links. (Baselines computed separately for evaluation.)
8. **Present**: dashboard shows overview/history, failure detail, evidence, ranked suspects, "investigate next" guidance, exportable report. Live logs stream via WS/SSE.
9. **Regression**: re-run selected tests; compare outcomes vs prior executions.

## 6. Dashboard pages (mandatory)

- **Overview**: health, recent runs, defect/localization summary.
- **Connected Projects**: add/remove (local path), detect/profile status.
- **Project Analysis**: structure, frameworks, routes/endpoints, surfaces, source index stats.
- **Test Cases**: discovered + recommended (with rationale), select/run.
- **Test Execution**: run controls, live progress, per-test status.
- **Error Explorer**: failures with console/network/API/backend evidence, stack traces, screenshots/trace links.
- **Fault Localization**: ranked suspicious locations, scores, evidence-backed explanation, code snippet (read-only).
- **Execution History**: runs, diffs/regressions, filters.
- **Reports**: generate/export JSON/HTML/CSV evidence bundles.
- **Live System Logs**: streaming, filter by severity/component/project/execution/correlation/test.
- **Settings**: paths, ports, redaction, retention/rotation, runner limits.

## 7. Execution & isolation model (summary; details in testing-and-isolation.md)

- Run tests against a **disposable run workspace** (git worktree or copy) never the user's only working copy; never mutate target source except an explicit, approved "apply suggestion" action (out of scope / report-only now).
- Inject only **synthetic/safe env**; denylist/ redact secret-like keys (`*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*KEY*` unless allowlisted). Record key names only.
- Each run gets isolated temp dirs + explicit ports chosen from a free range (never Saher ports). Subprocesses time-limited and killed on cancel.
- Browser runs in Playwright sandboxed context; artifacts stored under `runs/<execution_id>/`.

## 8. Repository layout (proposed)

```
autonomous-testing-assistant/
  docs/                      # planning + research docs (this pack)
  backend/                   # FastAPI app (Python)
    pyproject.toml
    src/ata/
      api/ routes/ schemas/
      core/ config/ logging/ db/
      projects/ adapters/       # base + mern
      analysis/ source/ discovery/ recommend/
      execution/ orchestrator/ playwright_bridge/ api_runner/ project_runner/
      evidence/ correlation/ localization/
      reporting/
    tests/ unit/ integration/
  dashboard/                 # Next.js (TS, Tailwind)
    src/ app/ components/ lib/
    tests/
  runner/                    # Node/TS helpers (Playwright execution, MERN AST assists if needed)
    package.json src/ tests/
  scripts/                   # dev/run helpers (no service install)
  data/                      # gitignored: sqlite db, logs, runs/ artifacts
  .gitignore
```
Single repo, clear module dirs (not microservices). `data/` gitignored.

## 9. Non-goals (now)

- No autonomous code patching/apply (report-only suggestions).
- No paid/external LLM.
- No cloud/CI deployment, no containers required to run the tool itself.
- No destructive actions on the target project without explicit approval.
