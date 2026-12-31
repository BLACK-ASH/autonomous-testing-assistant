"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import {
  executeTestSuite, generateTestSuite, listGeneratedSpecs, listProjects, listTestSuiteRuns,
  promoteTestSuite, validateTestSuite,
  type GeneratedSpecRow, type Project, type TestSuiteActionResult, type TestSuiteRun,
} from "@/lib/api";

function TestSuiteContent() {
  const params = useSearchParams();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(params.get("project") || "");
  const [specs, setSpecs] = useState<GeneratedSpecRow[]>([]);
  const [runs, setRuns] = useState<TestSuiteRun[]>([]);
  const [last, setLast] = useState<TestSuiteActionResult | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listProjects().then((d) => {
      setProjects(d.items);
      if (!projectId && d.items[0]) setProjectId(d.items[0].id);
    }).catch((e: Error) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function refresh() {
    if (!projectId) return;
    const [s, r] = await Promise.all([listGeneratedSpecs(projectId), listTestSuiteRuns(projectId)]);
    setSpecs(s.items);
    setRuns(r.items);
  }

  useEffect(() => {
    setLast(null);
    setError(null);
    setExpanded(null);
    setSelected([]);
    refresh().catch((e: Error) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  async function act(name: string, fn: () => Promise<TestSuiteActionResult>) {
    setBusy(name);
    setError(null);
    try {
      const result = await fn();
      setLast(result);
      if (result.specs) setSpecs(result.specs);
      await refresh();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  function toggle(id: string) {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  const chosen = selected.length ? selected : undefined;

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-2 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Project</div>
          <select className="rounded border border-slate-300 px-3 py-2 min-w-72" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">Select a project</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name} ({p.adapter_id})</option>)}
          </select>
        </label>
        <button disabled={!projectId || !!busy} onClick={() => act("generate", () => generateTestSuite(projectId))} className="rounded bg-slate-900 text-white px-4 py-2 text-sm disabled:opacity-50">
          {busy === "generate" ? "Generating..." : "Generate"}
        </button>
        <button disabled={!projectId || !!busy} onClick={() => act("validate", () => validateTestSuite(projectId))} className="rounded border border-slate-300 px-4 py-2 text-sm disabled:opacity-50">
          Validate
        </button>
        <button disabled={!projectId || !!busy || specs.filter((s) => s.status === "validated").length === 0} onClick={() => act("promote", () => promoteTestSuite(projectId, chosen))} className="rounded border border-slate-300 px-4 py-2 text-sm disabled:opacity-50">
          Promote on clean harness{selected.length ? ` (${selected.length})` : ""}
        </button>
        <button disabled={!projectId || !!busy || specs.filter((s) => s.status === "promoted").length === 0} onClick={() => act("execute", () => executeTestSuite(projectId, chosen))} className="rounded bg-slate-800 text-white px-4 py-2 text-sm disabled:opacity-50">
          Execute promoted{selected.length ? ` (${selected.length})` : ""}
        </button>
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}
      {busy ? <div className="mb-4 text-sm text-slate-500">Working: {busy}</div> : null}

      {last ? (
        <div className="mb-4 rounded border border-slate-200 bg-white p-4 text-sm">
          <div className="font-medium mb-1">Last action result</div>
          <div className="flex flex-wrap gap-4 text-slate-700">
            {last.stability ? <span>Stability: {last.stability.stable ? "stable" : "FAILED"} ({last.stability.repeats} runs, {last.stability.spec_count} specs)</span> : null}
            {last.adapter ? <span>Adapter contract: {String(last.adapter.contract_version || "unknown")}</span> : null}
            {last.generated !== undefined ? <span>Generated: {last.generated}</span> : null}
            {last.validated !== undefined ? <span>Validated: {last.validated}</span> : null}
            {last.promoted !== undefined ? <span>Promoted: {last.promoted} / rejected: {last.rejected}</span> : null}
            {last.tests_passed !== undefined ? <span>Passed: {last.tests_passed} / {last.tests_total}</span> : null}
          </div>
          {(last.execution_ids || []).length ? (
            <div className="mt-2 flex flex-wrap gap-3 text-xs">
              {last.execution_ids?.map((eid) => (
                <span key={eid} className="font-mono">
                  <Link className="underline text-slate-800" href={`/errors?execution_id=${encodeURIComponent(eid)}`}>{eid} evidence</Link>
                  {" · "}
                  <Link className="underline text-slate-800" href={`/execution?project=${encodeURIComponent(projectId)}`}>runs</Link>
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="mb-6 rounded border border-slate-200 bg-white p-4">
        <div className="flex items-center justify-between mb-2">
          <h2 className="font-medium">Generated test specs ({specs.length})</h2>
          <span className="text-xs text-slate-500">Deterministic IDs · closed vocabulary · provenance recorded</span>
        </div>
        <div className="overflow-auto text-sm">
          <table className="w-full">
            <thead>
              <tr className="text-left text-slate-500 text-xs">
                <th className="py-2 pr-3">Select</th>
                <th className="py-2 pr-3">ID / Strategy</th>
                <th className="py-2 pr-3">Kind</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2 pr-3">Name / Target</th>
                <th className="py-2">Provenance</th>
              </tr>
            </thead>
            <tbody>
              {specs.map((row) => (
                <tr key={row.spec_id} className="border-t border-slate-100 align-top">
                  <td className="py-2 pr-3"><input type="checkbox" checked={selected.includes(row.spec_id)} onChange={() => toggle(row.spec_id)} /></td>
                  <td className="py-2 pr-3 font-mono text-xs">
                    <button className="underline text-left" onClick={() => setExpanded(expanded === row.spec_id ? null : row.spec_id)}>{row.spec_id}</button>
                    <div className="text-slate-500">{row.generation} · v{row.schema_version}</div>
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs">{row.kind}</td>
                  <td className="py-2 pr-3 text-xs uppercase">{row.status}</td>
                  <td className="py-2 pr-3">
                    <div>{String(row.spec?.name || "")}</div>
                    <div className="font-mono text-xs text-slate-500">
                      {String((row.spec?.inputs as Record<string, unknown> | undefined)?.path || (row.spec?.inputs as Record<string, unknown> | undefined)?.url_path || "")}
                    </div>
                    {row.validation_reasons?.length ? <div className="text-xs text-amber-800">{row.validation_reasons.join("; ")}</div> : null}
                  </td>
                  <td className="py-2 text-xs text-slate-600">
                    <div>{String(row.provenance?.adapter_id || "")} / {String(row.provenance?.source_name || "")}</div>
                    <div className="font-mono text-slate-400">{String(row.provenance?.source_file || "")}</div>
                  </td>
                </tr>
              ))}
              {expanded ? (() => {
                const row = specs.find((s) => s.spec_id === expanded);
                if (!row) return null;
                return (
                  <tr className="border-t border-slate-200 bg-slate-50">
                    <td colSpan={6} className="p-3">
                      <div className="grid md:grid-cols-2 gap-4 text-xs">
                        <div>
                          <div className="font-medium mb-1">Steps</div>
                          <pre className="overflow-auto rounded bg-white border border-slate-200 p-2">{JSON.stringify(row.spec?.steps || [], null, 2)}</pre>
                        </div>
                        <div>
                          <div className="font-medium mb-1">Oracle &amp; provenance</div>
                          <pre className="overflow-auto rounded bg-white border border-slate-200 p-2">{JSON.stringify({ oracle: row.oracle, provenance: row.provenance, target_surface: row.spec?.target_surface }, null, 2)}</pre>
                        </div>
                      </div>
                    </td>
                  </tr>
                );
              })() : null}
              {specs.length === 0 && !busy ? (
                <tr><td className="py-3 text-slate-500" colSpan={6}>No generated specs. Analyze the project, then click Generate.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </div>

      <div className="rounded border border-slate-200 bg-white p-4">
        <h2 className="font-medium mb-2">Test suite workflow history ({runs.length})</h2>
        <div className="overflow-auto text-sm">
          <table className="w-full">
            <thead>
              <tr className="text-left text-slate-500 text-xs">
                <th className="py-2 pr-3">When</th>
                <th className="py-2 pr-3">Action</th>
                <th className="py-2 pr-3">Execution / Evidence</th>
                <th className="py-2">Summary</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr key={run.id} className="border-t border-slate-100 align-top text-xs">
                  <td className="py-2 pr-3 font-mono text-slate-500">{run.created_at}</td>
                  <td className="py-2 pr-3 uppercase">{run.action}</td>
                  <td className="py-2 pr-3 font-mono">
                    {run.execution_id ? <Link className="underline" href={`/errors?execution_id=${encodeURIComponent(run.execution_id)}`}>{run.execution_id}</Link> : "—"}
                  </td>
                  <td className="py-2 text-slate-700">{JSON.stringify(run.summary)}</td>
                </tr>
              ))}
              {runs.length === 0 ? <tr><td className="py-3 text-slate-500" colSpan={4}>No workflow runs yet.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

export default function TestSuitePage() {
  return <Shell title="Test Suite" description="Generate, validate, promote and execute versioned test specs with provenance and evidence links."><Suspense fallback={<div className="text-sm text-slate-500">Loading...</div>}><TestSuiteContent /></Suspense></Shell>;
}
