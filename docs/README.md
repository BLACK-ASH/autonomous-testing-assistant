# Autonomous Testing Assistant — Documentation

Phase 0–5 are implemented. `docs/evaluation.md` documents the Phase 5 seeded-defect
evaluation harness, baselines, metrics, and reproducible commands; `README.md` covers
setup, usage, testing, and safety.

## Architecture and research documents

- `architecture.md` — system architecture, module boundaries, data flow
- `technical-decisions.md` — stack/dependency decisions and justifications
- `data-model-and-logging.md` — SQLite entities and structured logging design
- `analysis-and-inference.md` — source analysis + evidence correlation + fault localization pipeline
- `testing-and-isolation.md` — test strategy, execution isolation, security
- `research-evaluation.md` — baselines, metrics, experiment methodology (planned spec)
- `evaluation.md` — implemented Phase 5 evaluation setup, fixture/ground truth, baselines, metrics, limitations
- `roadmap.md` — phased implementation plan with deliverables
- `risks-and-open-decisions.md` — risks and unresolved decisions

Where a planning document specifies future work, `README.md` and `evaluation.md` are
authoritative for implemented capabilities.
