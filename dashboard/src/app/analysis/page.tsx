"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { analyzeProject, getLatestAnalysis, listProjects, type Analysis, type Project } from "@/lib/api";

function Stat({ label, value }: { label: string; value: unknown }) {
  return (
    <div className="rounded border border-slate-200 bg-white p-3">
      <div className="text-xs text-slate-500">{label}</div>
      <div className="text-lg font-semibold">{String(value ?? "—")}</div>
    </div>
  );
}

function AnalysisContent() {
  const params = useSearchParams();
  const initial = params.get("project") || "";
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(initial);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listProjects().then((d) => {
      setProjects(d.items);
      if (!projectId && d.items[0]) setProjectId(d.items[0].id);
    }).catch((e) => setError(e.message));
  }, [projectId]);

  async function load(id: string) {
    if (!id) return;
    setBusy(true);
    setError(null);
    try {
      const res = await getLatestAnalysis(id);
      setAnalysis(res.analysis);
    } catch (e) {
      setAnalysis(null);
      setError(e instanceof Error ? e.message : "No analysis found");
    } finally {
      setBusy(false);
    }
  }

  async function runAnalysis() {
    if (!projectId) return;
    setBusy(true);
    setError(null);
    try {
      const res = await analyzeProject(projectId);
      setAnalysis(res.analysis);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Analysis failed");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (projectId) load(projectId).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  const summary = (analysis?.summary || {}) as Record<string, unknown>;
  const profile = (analysis?.profile || {}) as Record<string, unknown>;
  const surfaces = (analysis?.surfaces || []) as Array<Record<string, unknown>>;
  const tests = (analysis?.test_cases || []) as Array<Record<string, unknown>>;
  const files = (analysis?.source_files || []) as Array<Record<string, unknown>>;
  const envNames = (profile.env_key_names as string[] | undefined) || [];

  const frameworks = useMemo(() => ((profile.frameworks as string[]) || []).join(", ") || "—", [profile]);

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-3 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Project</div>
          <select className="rounded border border-slate-300 px-3 py-2 min-w-72" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">Select a project</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <button disabled={!projectId || busy} onClick={runAnalysis} className="rounded bg-slate-900 text-white px-4 py-2 text-sm disabled:opacity-50">
          {busy ? "Working..." : "Run analysis"}
        </button>
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}

      <div className="grid gap-3 md:grid-cols-5 mb-6">
        <Stat label="Files" value={summary.file_count} />
        <Stat label="Symbols" value={summary.symbol_count} />
        <Stat label="Surfaces" value={summary.surface_count} />
        <Stat label="API endpoints" value={summary.api_endpoint_count} />
        <Stat label="Existing tests" value={summary.test_case_count} />
      </div>

      {analysis && analysis.supported === false ? (
        <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          <div className="font-medium">Unsupported project (capabilities: none/minimal)</div>
          <div>{analysis.unsupported_reason || "No supported adapter capabilities were detected for this project."}</div>
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2 mb-6">
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Profile</h2>
          <div className="text-sm text-slate-700 space-y-1">
            <div><span className="text-slate-500">Frameworks:</span> {frameworks}</div>
            <div><span className="text-slate-500">Capabilities:</span> {(analysis?.capabilities || []).join(", ") || "none"}</div>
            <div><span className="text-slate-500">Env key names only:</span> {envNames.length ? envNames.join(", ") : "—"}</div>
            <div><span className="text-slate-500">Scripts:</span> {Object.keys((profile.scripts as object) || {}).length || 0}</div>
          </div>
        </div>
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Scripts (names/commands from package.json)</h2>
          <pre className="text-xs overflow-auto text-slate-700">{JSON.stringify(profile.scripts || {}, null, 2)}</pre>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Surfaces / routes</h2>
          <div className="max-h-80 overflow-auto text-xs">
            <table className="w-full">
              <thead><tr className="text-left text-slate-500"><th className="py-1 pr-2">kind</th><th className="py-1 pr-2">method</th><th className="py-1 pr-2">path</th></tr></thead>
              <tbody>
                {surfaces.map((s, i) => <tr key={String(s.id || i)} className="border-t border-slate-100"><td className="py-1 pr-2">{String(s.kind || "")}</td><td className="py-1 pr-2">{String(s.method || "")}</td><td className="py-1 pr-2 font-mono">{String(s.path || s.name || "")}</td></tr>)}
                {surfaces.length === 0 ? <tr><td className="py-2 text-slate-500" colSpan={3}>No surfaces found.</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Existing tests</h2>
          <div className="max-h-80 overflow-auto text-xs">
            <table className="w-full">
              <thead><tr className="text-left text-slate-500"><th className="py-1 pr-2">framework</th><th className="py-1 pr-2">path</th></tr></thead>
              <tbody>
                {tests.map((t, i) => <tr key={String(t.id || i)} className="border-t border-slate-100"><td className="py-1 pr-2">{String(t.framework || "")}</td><td className="py-1 pr-2 font-mono">{String(t.rel_path || t.name || "")}</td></tr>)}
                {tests.length === 0 ? <tr><td className="py-2 text-slate-500" colSpan={2}>No tests discovered.</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="mt-6 rounded border border-slate-200 bg-white p-4">
        <h2 className="font-medium mb-2">Indexed files ({files.length})</h2>
        <div className="max-h-72 overflow-auto text-xs font-mono text-slate-700">
          {files.map((f, i) => <div key={String(f.id || i)} className="border-t border-slate-100 py-1">{String(f.rel_path || "")}</div>)}
          {files.length === 0 ? <div className="text-slate-500">No JS/TS files indexed.</div> : null}
        </div>
      </div>
    </>
  );
}

export default function Page() {
  return (
    <Shell title="Project Analysis" description="Static project analysis: structure, scripts, env key names, routes/surfaces, symbols, and existing tests.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading analysis...</div>}>
        <AnalysisContent />
      </Suspense>
    </Shell>
  );
}
