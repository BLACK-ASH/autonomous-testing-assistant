"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { getLatestAnalysis, listProjects, listRecommendations, type Project, type Recommendation } from "@/lib/api";

function TestCasesContent() {
  const params = useSearchParams();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(params.get("project") || "");
  const [recs, setRecs] = useState<Recommendation[]>([]);
  const [testCases, setTestCases] = useState<Array<Record<string, unknown>>>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    listProjects()
      .then((d) => {
        setProjects(d.items);
        if (!projectId && d.items[0]) setProjectId(d.items[0].id);
      })
      .catch((e: Error) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!projectId) return;
    setBusy(true);
    setError(null);
    Promise.all([listRecommendations(projectId), getLatestAnalysis(projectId)])
      .then(([r, a]) => {
        setRecs(r.items);
        setTestCases(a.analysis.test_cases || []);
        setSelected([]);
      })
      .catch((e: Error) => {
        setRecs([]);
        setTestCases([]);
        setError(e.message);
      })
      .finally(() => setBusy(false));
  }, [projectId]);

  function toggle(id: string) {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  const launchHref = `/execution?project=${encodeURIComponent(projectId)}&tests=${encodeURIComponent(selected.join(","))}`;

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-3 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Project</div>
          <select
            className="rounded border border-slate-300 px-3 py-2 min-w-72"
            value={projectId}
            onChange={(e) => setProjectId(e.target.value)}
          >
            <option value="">Select a project</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        {selected.length > 0 ? (
          <Link href={launchHref} className="rounded bg-slate-900 text-white px-4 py-2 text-sm">
            Run {selected.length} selected test{selected.length === 1 ? "" : "s"}
          </Link>
        ) : null}
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}
      {busy ? <div className="mb-4 text-sm text-slate-500">Loading recommendations...</div> : null}

      <div className="mb-6 rounded border border-slate-200 bg-white p-4">
        <h2 className="font-medium mb-1">Recommended tests ({recs.length})</h2>
        <p className="text-xs text-slate-500 mb-3">
          Rule-based suggestions derived from the latest analysis snapshot. Rationale states only observed facts; it is not a coverage or correctness claim.
        </p>
        <div className="overflow-auto text-sm">
          <table className="w-full">
            <thead>
              <tr className="text-left text-slate-500 text-xs">
                <th className="py-2 pr-3">Select</th>
                <th className="py-2 pr-3">Kind</th>
                <th className="py-2 pr-3">Name / target</th>
                <th className="py-2 pr-3">Why recommended</th>
                <th className="py-2">Priority</th>
              </tr>
            </thead>
            <tbody>
              {recs.map((r) => (
                <tr key={r.id} className="border-t border-slate-100 align-top">
                  <td className="py-2 pr-3">
                    <input type="checkbox" checked={selected.includes(r.test_id)} onChange={() => toggle(r.test_id)} />
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs">{r.kind}</td>
                  <td className="py-2 pr-3">
                    <div className="font-medium">{r.name}</div>
                    <div className="font-mono text-xs text-slate-500">{String(r.target?.path || r.target?.url || r.target?.name || "")}</div>
                  </td>
                  <td className="py-2 pr-3 text-slate-700">{r.rationale}</td>
                  <td className="py-2 text-xs uppercase">{r.priority}</td>
                </tr>
              ))}
              {recs.length === 0 && !busy ? (
                <tr><td className="py-3 text-slate-500" colSpan={5}>No recommendations. Analyze the project first.</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </div>

      <div className="rounded border border-slate-200 bg-white p-4">
        <h2 className="font-medium mb-2">Discovered test cases ({testCases.length})</h2>
        <div className="overflow-auto text-xs">
          <table className="w-full">
            <thead>
              <tr className="text-left text-slate-500">
                <th className="py-1 pr-2">Name</th>
                <th className="py-1 pr-2">Framework</th>
                <th className="py-1">Path</th>
              </tr>
            </thead>
            <tbody>
              {testCases.map((t, i) => (
                <tr key={String(t.id || i)} className="border-t border-slate-100">
                  <td className="py-1 pr-2">{String(t.name || "")}</td>
                  <td className="py-1 pr-2">{String(t.framework || "")}</td>
                  <td className="py-1 font-mono">{String(t.rel_path || "")}</td>
                </tr>
              ))}
              {testCases.length === 0 ? <tr><td className="py-2 text-slate-500" colSpan={3}>No existing tests discovered.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

export default function Page() {
  return (
    <Shell title="Test Cases" description="Discovered and source-informed recommended cases with rationale.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading test cases...</div>}>
        <TestCasesContent />
      </Suspense>
    </Shell>
  );
}
