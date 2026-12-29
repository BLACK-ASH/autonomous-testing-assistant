"""Reproducible results export: JSONL, CSV, Markdown tables, research graph inputs."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from ata.evaluation.baselines import BASELINES

_SUMMARY_KEYS = [
    "detected", "reproduction", "symbol_top1", "symbol_top3", "symbol_top5",
    "file_top1", "file_top3", "file_top5", "mrr", "file_mrr",
    "symbol_precision_at_3", "symbol_recall_at_3", "evidence_completeness_pct",
    "regression_verified", "wall_time_s", "peak_rss_kb", "artifact_size_bytes",
]


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = sorted({k for row in rows for k in row})
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k) for k in fields})


def _individual_rows(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in runs:
        m = r.get("metrics") or {}
        row = {
            "experiment_id": r.get("experiment_id"),
            "repeat": r.get("repeat"),
            "defect_id": r.get("defect_id"),
            "defect_name": r.get("defect_name"),
            "defect_category": r.get("defect_category"),
            "ground_truth_file": r.get("ground_truth_file"),
            "ground_truth_symbol": r.get("ground_truth_symbol"),
            "baseline_id": r.get("baseline_id"),
            "baseline_name": r.get("baseline_name"),
            "test_suite": r.get("test_suite"),
            "evidence_scope": r.get("evidence_scope"),
            "status": r.get("status"),
            "execution_id": r.get("execution_id"),
            "variant_digest": r.get("variant_digest"),
            "tests_executed": m.get("coverage", {}).get("tests_executed"),
            "expected_failures_observed": ";".join(m.get("expected_failures_observed") or []),
            "first_rank_symbol": m.get("first_rank_symbol") or "",
            "first_rank_file": m.get("first_rank_file") or "",
            "prediction_count": m.get("prediction_count"),
            "top1_predictions": ";".join(
                f"{p.get('file_path')}:{p.get('symbol_name')}" for p in (r.get("predictions") or [])[:1]
            ),
        }
        for k in _SUMMARY_KEYS:
            row[k] = m.get(k)
        out.append(row)
    return out


def _summary_rows(aggregated: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for bid, data in aggregated["per_baseline"].items():
        row: dict[str, Any] = {
            "baseline_id": bid,
            "baseline_name": data["baseline"]["name"],
            "test_suite": data["baseline"]["test_suite"],
            "evidence_scope": data["baseline"]["evidence_scope"],
            "scoring": data["baseline"]["scoring"],
            "runs": data["runs"],
            "defects": data["defects"],
            "repeats": data["repeats"],
            "incomplete_runs": data["incomplete_runs"],
            "reproduction_rate": data["reproduction_rate"],
        }
        for k in _SUMMARY_KEYS:
            row[f"{k}_mean"] = data["metrics"][k]["mean"]
            row[f"{k}_variance"] = data["metrics"][k]["variance"]
            row[f"{k}_std"] = data["metrics"][k]["std"]
        rows.append(row)
    return rows


def _defect_rows(aggregated: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for bid, data in aggregated["per_baseline"].items():
        for did, d in data["per_defect"].items():
            rows.append({"baseline_id": bid, "defect_id": did, **d})
    return rows


def _tables_md(aggregated: dict[str, Any], manifest: dict[str, Any]) -> str:
    active = list(aggregated["per_baseline"])
    lines = [
        "# Phase 5 seeded-defect evaluation — results tables",
        "",
        f"- Experiment ID: `{manifest['experiment_id']}`",
        f"- Fixture: `{manifest['fixture_id']}`; defects: {aggregated['defect_count']}; repeats: {manifest['repeats']}",
        f"- Total runs: {aggregated['overall']['total_runs']}",
        "",
        "## Per-baseline summary (mean ± std across all defect x repeat runs)",
        "",
        "| Baseline | Suite | Evidence | Detection | Reproduction | Top-1 (symbol) | Top-3 (symbol) | MRR | Evidence % | Wall time (s) | Incomplete |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for bid, data in aggregated["per_baseline"].items():
        m = data["metrics"]
        lines.append(
            f"| {bid} | {data['baseline']['test_suite']} | {data['baseline']['evidence_scope']} | "
            f"{m['detected']['mean']:.3f} ± {m['detected']['std']:.3f} | "
            f"{data['reproduction_rate']:.3f} | "
            f"{m['symbol_top1']['mean']:.3f} ± {m['symbol_top1']['std']:.3f} | "
            f"{m['symbol_top3']['mean']:.3f} ± {m['symbol_top3']['std']:.3f} | "
            f"{m['mrr']['mean']:.3f} ± {m['mrr']['std']:.3f} | "
            f"{m['evidence_completeness_pct']['mean']:.1f} | "
            f"{m['wall_time_s']['mean']:.2f} | {data['incomplete_runs']} |"
        )
    lines.extend([
        "",
        "## Per-defect detection and Top-3 symbol accuracy (rate across repeats)",
        "",
        "| Defect | " + " | ".join(f"{b} detect" for b in active) + " | " + " | ".join(f"{b} top3" for b in active) + " |",
        "| --- | " + " | ".join("---" for _ in active * 2) + " |",
    ])
    defect_ids = manifest.get("selected_defects") or [d["id"] for d in manifest["ground_truth"]["defects"]]
    for did in defect_ids:
        det = [f"{aggregated['per_baseline'][b]['per_defect'][did]['detection_rate']:.2f}" for b in active]
        top3 = [f"{aggregated['per_baseline'][b]['per_defect'][did]['symbol_top3_rate']:.2f}" for b in active]
        lines.append(f"| {did} | " + " | ".join(det) + " | " + " | ".join(top3) + " |")
    lines.extend([
        "",
        "Interpretation rules: a prediction counts only when verified detection succeeded and the ranked candidate has failure-linked evidence; plausible-location matches are reported separately and never counted as exact successes.",
        "",
    ])
    return "\n".join(lines)


def _research_inputs_md(aggregated: dict[str, Any], manifest: dict[str, Any]) -> str:
    return "\n".join([
        "# Research write-up inputs — Phase 5",
        "",
        "## Methodology",
        "",
        "Controlled seeded-defect experiment on a self-contained MERN-shaped fixture.",
        "For each seeded defect, a clean variant is materialized from a single clean base fixture by applying exactly one upfront source patch.",
        "Each baseline runs against an isolated analysis/execution/localization cycle with a fixed test budget and deterministic scoring.",
        f"Repeats per (defect, baseline): {manifest['repeats']}. Ground truth is stored outside variant trees and is never exposed to the intelligence engine.",
        "",
        "## Baselines actually implemented",
        "",
        "| ID | Definition | Test suite | Evidence scope | Scoring |",
        "| --- | --- | --- | --- | --- |",
        *[f"| {bid} | {BASELINES[bid]['name']} | {BASELINES[bid]['test_suite']} | {BASELINES[bid]['evidence_scope']} | {BASELINES[bid]['scoring']} |" for bid in aggregated["per_baseline"]],
        "",
        "## Metrics",
        "",
        "Detection rate, reproduction rate (defects failing across all repeats / detected defects), workflow/surface coverage, Top-1/Top-3/Top-5 accuracy, MRR, Precision@k/Recall@k at file and symbol granularity, evidence completeness checklist %, execution time, peak child RSS, artifact size, and clean-base regression verification. Aggregated means exclude incomplete runs; incomplete-run counts are reported separately.",
        "Exact (file, symbol) match against the primary ground-truth location is required for a successful localization; plausible nearby locations are tracked separately.",
        "",
        "## Measured results (no interpretation added)",
        "",
        f"Total runs: {aggregated['overall']['total_runs']}; overall detection rate: {aggregated['overall']['detection_rate']:.4f}; overall symbol Top-1: {aggregated['overall']['symbol_top1_accuracy']:.4f}; overall MRR: {aggregated['overall']['mrr']:.4f}.",
        "",
        "See `tables.md`, `baseline_summary.csv`, `defect_breakdown.csv`, `results.csv`, and `research_graphs.json` in this bundle for full values and repeated-run variance.",
        "",
        "## Limitations and threats to validity",
        "",
        "- Seeded defects in a small MERN-shaped prototype, not real-world production defects (construct validity).",
        "- Only 12 defects and one fixture family; results do not generalize beyond this prototype (external validity).",
        "- Without coverage instrumentation, Ochiai/test-implication SBFL is weak on logic defects that produce assertion failures without in-project stack frames; detection and localization are reported separately.",
        "- Stack-trace availability varies by defect; browser-only and stack-only baselines are blind to defects outside their evidence scope.",
        "- Test generation is best-effort static surface discovery, not exhaustive workflow coverage.",
        "- Peak RSS uses child-process rusage high-water mark across the runner process; wall time includes sandbox startup and browser launch.",
        "- Repeatability on the same host with pinned local toolchain versions is verified; cross-machine absolute timings are not claimed comparable.",
        "",
        "## Reproducibility",
        "",
        "Run `python3 scripts/run_evaluation.py --repeats 3 --output data/evaluation` from the repository root with the backend venv active and the Phase 4 isolation prerequisites present.",
        "The seed, fixture digests, tool versions, baseline configurations, and every individual run are recorded in `manifest.json` and `runs.jsonl`.",
        "",
    ])


def write_results(output_dir: Path | str, runs: list[dict[str, Any]], aggregated: dict[str, Any], manifest: dict[str, Any]) -> dict[str, str]:
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "manifest.json": out / "manifest.json",
        "runs.jsonl": out / "runs.jsonl",
        "aggregated.json": out / "aggregated.json",
        "results.csv": out / "results.csv",
        "baseline_summary.csv": out / "baseline_summary.csv",
        "defect_breakdown.csv": out / "defect_breakdown.csv",
        "tables.md": out / "tables.md",
        "research_inputs.md": out / "research_inputs.md",
        "research_graphs.json": out / "research_graphs.json",
    }
    paths["manifest.json"].write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    paths["runs.jsonl"].write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in runs) + ("\n" if runs else ""),
        encoding="utf-8",
    )
    paths["aggregated.json"].write_text(json.dumps(aggregated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _write_csv(paths["results.csv"], _individual_rows(runs))
    _write_csv(paths["baseline_summary.csv"], _summary_rows(aggregated))
    _write_csv(paths["defect_breakdown.csv"], _defect_rows(aggregated))
    paths["tables.md"].write_text(_tables_md(aggregated, manifest), encoding="utf-8")
    paths["research_inputs.md"].write_text(_research_inputs_md(aggregated, manifest), encoding="utf-8")
    active = list(aggregated["per_baseline"])
    graphs = {
        "experiment_id": manifest["experiment_id"],
        "baseline_names": active,
        "per_baseline": {
            bid: {k: v for k, v in data["metrics"].items() if k in _SUMMARY_KEYS}
            for bid, data in aggregated["per_baseline"].items()
        },
        "per_defect": {
            did: {
                bid: aggregated["per_baseline"][bid]["per_defect"][did]
                for bid in active
            }
            for did in (manifest.get("selected_defects") or [d["id"] for d in manifest["ground_truth"]["defects"]])
        },
        "runs": [
            {
                "baseline_id": r["baseline_id"],
                "defect_id": r["defect_id"],
                "repeat": r["repeat"],
                "detected": r["metrics"]["detected"],
                "symbol_top1": r["metrics"]["symbol_top1"],
                "mrr": r["metrics"]["mrr"],
                "wall_time_s": r["metrics"]["wall_time_s"],
            }
            for r in runs
        ],
    }
    paths["research_graphs.json"].write_text(json.dumps(graphs, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {name: str(path) for name, path in paths.items()}
