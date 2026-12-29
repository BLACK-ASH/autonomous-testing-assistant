"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import {
  API_BASE,
  ensureSession,
  cancelExecution,
  getExecution,
  listExecutionEvidence,
  listExecutions,
  listProjects,
  startExecution,
  type EvidenceItem,
  type Execution,
  type Project,
} from "@/lib/api";

const TERMINAL = new Set(["passed", "failed", "cancelled", "blocked", "timeout"]);

function ExecutionContent() {
  const params = useSearchParams();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState(params.get("project") || "");
  const [selectedIds, setSelectedIds] = useState<string[]>(() => (params.get("tests") || "").split(",").filter(Boolean));
  const [executions, setExecutions] = useState<Execution[]>([]);
  const [executionId, setExecutionId] = useState(params.get("execution") || "");
  const [execution, setExecution] = useState<Execution | null>(null);
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [live, setLive] = useState<string[]>([]);
  const [sourceFilter, setSourceFilter] = useState("");
  const [baseUrl, setBaseUrl] = useState("http://127.0.0.1:18080");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const activeIdRef = useRef(params.get("execution") || "");

  useEffect(() => {
    listProjects()
      .then((d) => {
        setProjects(d.items);
        if (!projectId && d.items[0]) setProjectId(d.items[0].id);
      })
      .catch((e: Error) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refreshList = useCallback(async (pid: string) => {
    if (!pid) return;
    const d = await listExecutions(pid);
    setExecutions(d.items);
    if (!activeIdRef.current && d.items[0]) setExecutionId(d.items[0].id);
  }, []);

  const refreshOne = useCallback(async (eid: string) => {
    if (!eid) return;
    const [ex, ev] = await Promise.all([
      getExecution(eid),
      listExecutionEvidence(eid, sourceFilter ? { source: sourceFilter } : {}),
    ]);
    setExecution(ex.execution);
    setEvidence(ev.items);
  }, [sourceFilter]);

  useEffect(() => {
    activeIdRef.current = executionId;
    setLive([]);
    if (executionId) refreshOne(executionId).catch((e: Error) => setError(e.message));
  }, [executionId, refreshOne]);

  useEffect(() => {
    if (!projectId) return;
    refreshList(projectId).catch((e: Error) => setError(e.message));
  }, [projectId, refreshList]);

  // Live progress from SSE stream plus polling for terminal status.
  useEffect(() => {
    let cancelled = false;
    let es: EventSource | null = null;
    const onLog = (event: MessageEvent) => {
      try {
        const item = JSON.parse(event.data) as Record<string, unknown>;
        if (item.execution_id && item.execution_id === activeIdRef.current) {
          const line = `${String(item.kind || item.event_type || "event")}: ${String(item.message || "")}`;
          setLive((prev) => [...prev.slice(-80), line]);
        }
      } catch {
        // ignore malformed stream frames
      }
    };
    void ensureSession()
      .then(() => {
        if (cancelled) return;
        es = new EventSource(`${API_BASE}/api/logs/stream`, { withCredentials: true });
        es.addEventListener("log", onLog as EventListener);
      })
      .catch((e: Error) => setError(e.message));
    return () => {
      cancelled = true;
      es?.close();
    };
  }, []);

  useEffect(() => {
    if (!executionId || (execution && TERMINAL.has(execution.status))) return;
    const timer = setInterval(() => {
      refreshOne(executionId).catch((e: Error) => setError(e.message));
      refreshList(projectId).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [executionId, execution?.status, projectId, refreshOne, refreshList]);

  async function launch() {
    if (!projectId) return;
    setBusy(true);
    setError(null);
    try {
      const res = await startExecution({
        project_id: projectId,
        base_url: baseUrl,
        ...(selectedIds.length ? { test_ids: selectedIds } : {}),
      });
      setExecutionId(res.execution.id);
      setExecution(res.execution);
      setEvidence([]);
      await refreshList(projectId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Launch failed");
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!executionId) return;
    setBusy(true);
    setError(null);
    try {
      await cancelExecution(executionId);
      await refreshOne(executionId);
      await refreshList(projectId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Cancel failed");
    } finally {
      setBusy(false);
    }
  }

  const active = execution && execution.id === executionId ? execution : null;
  const summary = (active?.summary || {}) as Record<string, unknown>;
  const results = Array.isArray(summary.results) ? (summary.results as Array<Record<string, unknown>>) : [];

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-3 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Project</div>
          <select
            className="rounded border border-slate-300 px-3 py-2 min-w-72"
            value={projectId}
            onChange={(e) => { setProjectId(e.target.value); setSelectedIds([]); setExecutionId(""); setExecution(null); }}
          >
            <option value="">Select a project</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Execution</div>
          <select className="rounded border border-slate-300 px-3 py-2 min-w-72" value={executionId} onChange={(e) => setExecutionId(e.target.value)}>
            <option value="">Select an execution</option>
            {executions.map((x) => <option key={x.id} value={x.id}>{x.id} · {x.status}</option>)}
          </select>
        </label>
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Loopback base URL</div>
          <input
            className="rounded border border-slate-300 px-3 py-2 w-64 font-mono text-xs"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://127.0.0.1:18080"
          />
        </label>
        <button disabled={!projectId || busy} onClick={launch} className="rounded bg-slate-900 text-white px-4 py-2 text-sm disabled:opacity-50">
          {busy ? "Working..." : selectedIds.length ? `Launch ${selectedIds.length} selected test${selectedIds.length === 1 ? "" : "s"}` : "Launch recommended tests"}
        </button>
        {active && !TERMINAL.has(active.status) ? (
          <button disabled={busy} onClick={cancel} className="rounded border border-red-300 bg-red-50 text-red-800 px-4 py-2 text-sm">
            Cancel execution
          </button>
        ) : null}
        {active ? (
          <Link href={`/errors?execution=${encodeURIComponent(active.id)}`} className="rounded border border-slate-300 px-4 py-2 text-sm text-slate-700">
            Open in Error Explorer
          </Link>
        ) : null}
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}

      <div className="grid gap-4 lg:grid-cols-2 mb-6">
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Status &amp; progress</h2>
          {active ? (
            <div className="text-sm space-y-2">
              <div><span className="text-slate-500">ID:</span> <span className="font-mono">{active.id}</span></div>
              <div><span className="text-slate-500">Status:</span> <span className="font-semibold uppercase">{active.status}</span></div>
              <div><span className="text-slate-500">Started:</span> {active.started_at} <span className="text-slate-500">Finished:</span> {active.finished_at || "—"}</div>
              <div className="mt-2 text-xs"><a className="underline" href={`/localization?execution=${encodeURIComponent(active.id)}`}>Open fault localization</a> · <a className="underline" href={`/errors?execution=${encodeURIComponent(active.id)}`}>Open correlated errors</a></div>
              <div><span className="text-slate-500">Original project unchanged:</span> {String(summary.original_project_unchanged ?? "—")}</div>
              {results.length ? (
                <table className="w-full text-xs mt-2">
                  <thead><tr className="text-left text-slate-500"><th className="py-1">Test</th><th className="py-1">Status</th><th className="py-1">Duration</th></tr></thead>
                  <tbody>
                    {results.map((r, i) => (
                      <tr key={i} className="border-t border-slate-100">
                        <td className="py-1 font-mono">{String(r.test_id || "")}</td>
                        <td className="py-1">{String(r.status || "")}</td>
                        <td className="py-1">{String(r.duration_ms ?? "—")} ms</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
            </div>
          ) : <div className="text-sm text-slate-500">No execution selected.</div>}
        </div>
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Live stream</h2>
          <div className="max-h-60 overflow-auto font-mono text-xs text-slate-700 space-y-1">
            {live.length ? live.map((line, i) => <div key={i}>{line}</div>) : <div className="text-slate-500">Waiting for events...</div>}
          </div>
        </div>
      </div>

      <div className="rounded border border-slate-200 bg-white p-4">
        <div className="mb-2 flex items-center gap-3">
          <h2 className="font-medium">Evidence ({evidence.length})</h2>
          <label className="text-xs text-slate-600">
            Source:{" "}
            <select className="rounded border border-slate-300 px-2 py-1" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
              <option value="">all</option>
              {["browser", "api", "backend", "project_test", "system"].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
        </div>
        <div className="max-h-96 overflow-auto text-xs">
          <table className="w-full">
            <thead>
              <tr className="text-left text-slate-500">
                <th className="py-1 pr-2">Time</th>
                <th className="py-1 pr-2">Source</th>
                <th className="py-1 pr-2">Test</th>
                <th className="py-1 pr-2">Severity</th>
                <th className="py-1 pr-2">Kind</th>
                <th className="py-1">Message</th>
              </tr>
            </thead>
            <tbody>
              {evidence.map((e) => (
                <tr key={e.id} className="border-t border-slate-100 align-top">
                  <td className="py-1 pr-2 font-mono text-slate-500">{e.ts}</td>
                  <td className="py-1 pr-2">{e.source}</td>
                  <td className="py-1 pr-2 font-mono">{e.test_id || "—"}</td>
                  <td className="py-1 pr-2">{e.severity}</td>
                  <td className="py-1 pr-2">{e.kind}</td>
                  <td className="py-1 whitespace-pre-wrap">{e.message}</td>
                </tr>
              ))}
              {evidence.length === 0 ? <tr><td className="py-2 text-slate-500" colSpan={6}>No evidence for this selection.</td></tr> : null}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

export default function Page() {
  return (
    <Shell title="Test Execution" description="Run controls, live progress, per-test status, and correlated evidence.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading executions...</div>}>
        <ExecutionContent />
      </Suspense>
    </Shell>
  );
}
