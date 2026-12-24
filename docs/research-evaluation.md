# Research Evaluation Plan

## 1. Research question

**Does combining source-informed test generation and correlated browser/API/backend runtime evidence improve defect localization compared to single-evidence or baseline techniques, for MERN web applications (method stack-independent)?**

Sub-questions:
- Does source-informed test selection/generation increase defect detection and workflow coverage vs unguided/existing tests only?
- Does correlated multi-source evidence improve localization (Top-k/MRR) vs browser-only or stack-trace-only?
- What is the overhead (time/memory) of analysis and correlation?

## 2. Baselines (comparative)

| ID | Baseline | Description |
|---|---|---|
| B0 | Existing/project tests only | Run discovered project tests; no generated cases. |
| B1 | Browser-only evidence | Failures/localization from Playwright console/network/page errors only. |
| B2 | Stack-trace/runtime only | Localization from backend/test stack traces only. |
| B3 | SBFL Ochiai only | Spectrum-based ranking using pass/fail participation/coverage when available. |
| B4 | Source-informed tests only | Generated/recommended cases from source analysis, but localization uses single evidence source (B1 or B2). |
| B5 | Combined (proposed) | Source-informed tests + correlated browser/API/backend evidence + combined Ochiai+evidence score. |

Keep conditions identical except the varied factor (same defects, same environment, same budgets).

## 3. Defect sources / ground truth

*(Unresolved choice — see open decisions; plan supports both.)*

- **Seeded defects (controlled):** inject known bugs into fixture MERN app (wrong condition, missing validation, bad route mapping, uncaught exception, UI handler error). Ground truth = injected file/line/symbol.
- **Real defects:** select reproducible issues/commits from small open-source MERN apps (buggy commit vs fixed). Ground truth = fixing diff locations.
- Each defect labeled: type (UI, API, backend, integration), severity, observable symptom.

Minimum evaluation set (target): >= 10 seeded defects across categories; stretch = real defects.

## 4. Metrics

### Detection / reproduction
- **Defect detection rate** = defects with >=1 failing test / total defects.
- **Reproduction rate** = defects reproducibly failing across N repeats / detected defects.
- **Workflow/surface coverage** = surfaces exercised / surfaces discovered (routes/endpoints/pages).

### Localization
- **Top-1 accuracy** = % defects where true faulty element ranked #1.
- **Top-5 accuracy** = % within top 5.
- **Mean Reciprocal Rank (MRR)** = mean(1/rank of first true element).
- **Precision@k / Recall@k** at file and function granularity.
- (Report both file-level and function/symbol-level where ground truth allows.)

### Explanation/usefulness (lightweight)
- **Evidence completeness**: does report include symptom, stack/trace, mapped source, rationale? (checklist %).
- **Manual investigation time** (optional small study): time to identify fix location with report vs raw logs.

### Efficiency
- **Execution time** per run / per defect.
- **Peak memory** (RSS) for analysis+orchestration.
- **Artifact size**.

### Regression
- **Regression verification success** = previously failing tests passing after fix / previously failing tests.

## 5. Experiment procedure

For each defect D under each baseline B:
1. Reset to clean workspace at buggy version.
2. Run analysis (same config) — record profile/index stats.
3. Execute tests per baseline B (fixed budget: max N tests / T minutes).
4. Collect evidence/artifacts.
5. Compute localization ranking.
6. Score against ground truth (file/line/symbol match rules defined upfront).
7. Repeat R times (>=3) for reproducibility; report mean ± variance.

Store all inputs/outputs as an experiment bundle (`data/runs/` + DB rows + exported JSON).

## 6. Data to capture per run

- baseline_id, defect_id, project/commit, tool versions, config hash
- tests executed/passed/failed, surfaces covered
- evidence counts by type, correlation counts
- ranked suspects (top 10) with scores/components
- localization rank of ground truth, Top-1/5/MRR contributions
- time/memory, artifact paths

## 7. Reporting

- Tables: per-baseline metrics (detection, Top-1/5, MRR, precision/recall, time/memory).
- Per-defect breakdown (where combined helps/fails).
- Ablation: B1 vs B2 vs B3 vs B5; source-informed on/off.
- Threats to validity: small defect set, MERN-only prototype, stack-trace availability depends on app, coverage best-effort.

## 8. Reproducibility checklist

- Pinned deps; recorded versions.
- Fixed random seeds (if any).
- Synthetic env; no external services.
- Ephemeral ports; isolated workspaces.
- Exported experiment bundle (DB + artifacts + reports).
