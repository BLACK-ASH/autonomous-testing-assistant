"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import {
  getExecutionDetail,
  getRegression,
  listHistory,
  listProjects,
  type ExecutionDetail,
  type HistoryItem,
  type Project,
  type RegressionResponse,
} from "@/lib/api";

function badgeClass(status: string): string {
  if (status === "passed" || status === "fixed") return "bg-emerald-50 text-emerald-700 border-emerald-200";
  if (status === "failed" || status === "new_fail" || status === "persistent") return "bg-rose-50 text-rose-700 border-rose-200";
  if (status === "flaky_candidate") return "bg-amber-50 text-amber-700 border-amber-200";
  return "bg-slate-100 text-slate-700 border-slate-200";
}

function HistoryContent() {
  const params = useSearchParams();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(params.get("project") || "");
  const [status, setStatus] = useState("");
  const [trigger, setTrigger] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [regression, setRegression] = useState<RegressionResponse | null>(null);
  const [detail, setDetail] = useState<ExecutionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const limit = 25;

  useEffect(() => {
    listProjects()
      .then((d) => setProjects(d.items))
      .catch((e: Error) => setError(e.message));
  }, []);

  const refresh = useCallback(async () => {
    setBusy(true);
    try {
      const d = await listHistory({
        project_id: projectId || undefined,
        status: status || undefined,
        trigger: trigger || undefined,
        q: q || undefined,
        limit,
        offset,
      });
      setItems(d.items);
      setTotal(d.total);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [projectId, status, trigger, q, offset]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const compare = async (id: string) => {
    try {
      const [reg, det] = await Promise.all([getRegression(id), getExecutionDetail(id)]);
      setRegression(reg);
      setDetail(det.execution);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const projectName = (id: string) => projects.find((p) => p.id === id)?.name || id;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end gap-3 rounded border border-slate-200 bg-white p-4">
        <label className="text-xs text-slate-600">
          Project
          <select className="mt-1 block rounded border border-slate-300 px-2 py-1 text-sm" value={projectId} onChange={(e) => { setProjectId(e.target.value); setOffset(0); }}>
            <option value="">All projects</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label className="text-xs text-slate-600">
          Status
          <select className="mt-1 block rounded border border-slate-300 px-2 py-1 text-sm" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}>
            <option value="">All</option>
            {["passed", "failed", "cancelled", "blocked", "timeout"].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="text-xs text-slate-600">
          Trigger
          <select className="mt-1 block rounded border border-slate-300 px-2 py-1 text-sm" value={trigger} onChange={(e) => { setTrigger(e.target.value); setOffset(0); }}>
            <option value="">All</option>
            {["manual", "scheduled", "api"].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
        <label className="text-xs text-slate-600">
          Search
          <input className="mt-1 block rounded border border-slate-300 px-2 py-1 text-sm" placeholder="id, project, result" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0); }} />
        </label>
        <button className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white" onClick={() => void refresh()} disabled={busy}>
          {busy ? "Loading…" : "Refresh"}
        </button>
      </div>

      {error && <div className="rounded border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}

      <div className="overflow-x-auto rounded border border-slate-200 bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
            <tr>
              <th className="p-3">Execution</th>
              <th className="p-3">Status</th>
              <th className="p-3">Project</th>
              <th className="p-3">Started / Finished</th>
              <th className="p-3">Tests</th>
              <th className="p-3">Actions</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.id} className="border-b border-slate-100 last:border-0">
                <td className="p-3 font-mono text-xs">{item.id}</td>
                <td className="p-3"><span className={`rounded border px-2 py-0.5 text-xs ${badgeClass(item.status)}`}>{item.status}</span></td>
                <td className="p-3">{projectName(item.project_id)}</td>
                <td className="p-3 text-xs text-slate-600">
                  <div>{item.started_at}</div>
                  <div>{item.finished_at || "—"}</div>
                </td>
                <td className="p-3 text-xs text-slate-600">
                  {item.tests_total === null ? "—" : `${item.tests_passed ?? 0}/${item.tests_total} passed, ${item.tests_failed ?? 0} failed`}
                  {item.source_hash && <div className="font-mono text-slate-400">{String(item.source_hash).slice(0, 12)}</div>}
                </td>
                <td className="p-3 text-xs space-x-2">
                  <Link className="text-sky-700 hover:underline" href={`/execution?execution=${encodeURIComponent(item.id)}`}>Open</Link>
                  <button className="text-sky-700 hover:underline" onClick={() => void compare(item.id)}>Compare</button>
                </td>
              </tr>
            ))}
            {!items.length && !busy && <tr><td colSpan={6} className="p-6 text-center text-slate-500">No executions match the current filters.</td></tr>}
          </tbody>
        </table>
      </div>

      <div className="flex items-center gap-3 text-xs text-slate-600">
        <button className="rounded border border-slate-300 px-2 py-1 disabled:opacity-50" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</button>
        <span>{total} total (showing {items.length})</span>
        <button className="rounded border border-slate-300 px-2 py-1 disabled:opacity-50" disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>Next</button>
      </div>

      {regression && (
        <section className="space-y-3 rounded border border-slate-200 bg-white p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-base font-semibold text-slate-800">
              Regression comparison: <span className="font-mono text-xs">{regression.target.id}</span>
            </h2>
            <Link className="text-xs text-sky-700 hover:underline" href={`/reports?execution=${encodeURIComponent(regression.target.id)}`}>Export evidence bundle</Link>
          </div>
          <p className="text-xs text-slate-500">
            Baseline: {regression.baseline ? <span className="font-mono">{regression.baseline.id}</span> : "none"} · window {regression.window_size} · deterministic: {String(regression.deterministic)}
            {detail && ` · evidence: ${detail.evidence_count}, correlations: ${detail.correlations_count}`}
          </p>
          <div className="flex flex-wrap gap-2 text-xs">
            {Object.entries(regression.counts).map(([key, value]) => (
              <span key={key} className={`rounded border px-2 py-0.5 ${badgeClass(key)}`}>{key}: {value}</span>
            ))}
            <span className="rounded border border-slate-200 bg-slate-100 px-2 py-0.5">unchanged: {regression.unchanged}</span>
          </div>
          {!regression.evidence_complete && (
            <div className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-800">
              Incomplete historical evidence — some tests/runs were not classified.
              {regression.incomplete_executions.length > 0 && <div>Executions without outcomes: {regression.incomplete_executions.join(", ")}</div>}
              {regression.incomplete_tests.length > 0 && <div>Tests missing in baseline/target: {regression.incomplete_tests.join(", ")}</div>}
            </div>
          )}
          <div className="overflow-x-auto rounded border border-slate-200">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500"><tr><th className="p-2">Test</th><th className="p-2">Classification</th><th className="p-2">Base → Target</th><th className="p-2">Flips / Samples</th></tr></thead>
              <tbody>
                {regression.classifications.map((c) => (
                  <tr key={c.test_id} className="border-t border-slate-100">
                    <td className="p-2 font-mono">{c.test_id}</td>
                    <td className="p-2"><span className={`rounded border px-2 py-0.5 ${badgeClass(c.classification)}`}>{c.classification}</span></td>
                    <td className="p-2">{c.baseline_status ?? "—"} → {c.target_status ?? "—"}</td>
                    <td className="p-2">{c.flips} / {c.sample_size}</td>
                  </tr>
                ))}
                {!regression.classifications.length && <tr><td colSpan={4} className="p-3 text-slate-500">No classified changes.</td></tr>}
              </tbody>
            </table>
          </div>
          <details className="text-xs text-slate-500">
            <summary className="cursor-pointer">Classification definitions</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              {Object.entries(regression.definitions).map(([k, v]) => <li key={k}><span className="font-semibold">{k}</span>: {v}</li>)}
            </ul>
          </details>
        </section>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Shell title="Execution History" description="Runs, regressions, comparisons, filters.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading history…</div>}>
        <HistoryContent />
      </Suspense>
    </Shell>
  );
}
