"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Shell } from "@/components/Shell";
import { analyzeProject, createProject, deleteProject, listProjects, type Project } from "@/lib/api";

export default function Page() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [name, setName] = useState("");
  const [rootPath, setRootPath] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    const data = await listProjects();
    setProjects(data.items);
  }

  useEffect(() => {
    refresh().catch((e) => setError(e.message));
  }, []);

  async function onConnect(e: React.FormEvent) {
    e.preventDefault();
    setBusy("connect");
    setError(null);
    try {
      await createProject({ name: name.trim() || undefined, root_path: rootPath.trim() });
      setName("");
      setRootPath("");
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to connect project");
    } finally {
      setBusy(null);
    }
  }

  async function onAnalyze(id: string) {
    setBusy(id);
    setError(null);
    try {
      await analyzeProject(id);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Analysis failed");
    } finally {
      setBusy(null);
    }
  }

  async function onDelete(id: string) {
    setBusy(id);
    setError(null);
    try {
      await deleteProject(id);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Delete failed");
    } finally {
      setBusy(null);
    }
  }

  return (
    <Shell title="Connected Projects" description="Connect a local project by path. No project secrets are stored (env key names only).">
      <form onSubmit={onConnect} className="mb-6 rounded border border-slate-200 bg-white p-4 grid gap-3 md:grid-cols-3">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Project name (optional)</div>
          <input className="w-full rounded border border-slate-300 px-3 py-2" value={name} onChange={(e) => setName(e.target.value)} placeholder="my-local-app" />
        </label>
        <label className="text-sm md:col-span-2">
          <div className="mb-1 text-slate-600">Local project path</div>
          <div className="flex gap-2">
            <input className="w-full rounded border border-slate-300 px-3 py-2 font-mono text-xs" value={rootPath} onChange={(e) => setRootPath(e.target.value)} placeholder="/home/ashif/Code/my-app" required />
            <button disabled={busy !== null} className="rounded bg-slate-900 text-white px-4 py-2 text-sm disabled:opacity-50" type="submit">
              {busy === "connect" ? "Connecting..." : "Connect"}
            </button>
          </div>
        </label>
      </form>

      {error ? <div className="mb-4 rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</div> : null}

      <div className="rounded border border-slate-200 bg-white overflow-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 text-slate-600 text-xs">
            <tr>
              { ["name", "path", "adapter", "capabilities", "status", "actions"].map((h) => <th key={h} className="text-left px-3 py-2 font-medium">{h}</th>) }
            </tr>
          </thead>
          <tbody>
            {projects.length === 0 ? (
              <tr><td className="px-3 py-6 text-slate-500" colSpan={6}>No projects connected yet.</td></tr>
            ) : projects.map((p) => (
              <tr key={p.id} className="border-t border-slate-100 align-top">
                <td className="px-3 py-2 font-medium">{p.name}</td>
                <td className="px-3 py-2 font-mono text-xs text-slate-600">{p.root_path}</td>
                <td className="px-3 py-2">{p.adapter_id}</td>
                <td className="px-3 py-2 text-xs text-slate-600">{(p.capabilities && p.capabilities.length) ? p.capabilities.join(", ") : <span className="text-amber-700">none</span>}</td>
                <td className="px-3 py-2">
                  <div>{p.status}</div>
                  {!p.supported && p.unsupported_reason ? <div className="text-xs text-amber-700 mt-1 max-w-xs">{p.unsupported_reason}</div> : null}
                </td>
                <td className="px-3 py-2">
                  <div className="flex gap-2">
                    <button disabled={busy !== null} onClick={() => onAnalyze(p.id)} className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-50 disabled:opacity-50">Analyze</button>
                    <Link href={`/analysis?project=${encodeURIComponent(p.id)}`} className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-50">View analysis</Link>
                    <button disabled={busy !== null} onClick={() => onDelete(p.id)} className="rounded border border-red-200 px-2 py-1 text-xs text-red-700 hover:bg-red-50 disabled:opacity-50">Remove</button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-xs text-slate-500">Phase 1: filesystem path connect + static analysis only. No scripts executed, no secrets stored.</p>
    </Shell>
  );
}
