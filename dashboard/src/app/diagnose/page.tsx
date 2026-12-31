"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Shell } from "@/components/Shell";
import {
  API_BASE,
  ensureSession,
  getMonitorCapabilities,
  listMonitorEvents,
  listMonitorSessions,
  listProjects,
  listStaleSurfaces,
  reanalyzeMonitoring,
  startMonitorSession,
  stopMonitorSession,
  type MonitorCapabilities,
  type MonitorEvent,
  type MonitorEventType,
  type MonitorSession,
  type MonitorSourceName,
  type Project,
  type StaleSurface,
} from "@/lib/api";

const SOURCE_LABELS: { key: MonitorSourceName; label: string }[] = [
  { key: "source_change", label: "Source changes" },
  { key: "backend_log", label: "Backend stdout/stderr" },
  { key: "http_exchange", label: "HTTP exchanges" },
  { key: "browser", label: "Browser console & errors" },
];

const EVENT_TYPES: MonitorEventType[] = [
  "source_change",
  "backend_log",
  "http_exchange",
  "browser_console",
  "browser_page_error",
];

function sourceRef(ev: MonitorEvent): string {
  const p = (ev.payload || {}) as Record<string, unknown>;
  const parts: string[] = [];
  if (ev.file) parts.push(ev.line ? `${ev.file}:${ev.line}` : ev.file);
  if (p.rel_path) parts.push(String(p.rel_path));
  const ref = p.source_ref as Record<string, unknown> | undefined;
  const sur = p.surface as Record<string, unknown> | undefined;
  if (ref?.symbol_name) parts.push(`(${String(ref.symbol_name)})`);
  else if (sur?.symbol_name) parts.push(`(${String(sur.symbol_name)})`);
  if (sur?.route_path) parts.push(`${String(sur.method || "")} ${String(sur.route_path)}`.trim());
  return parts.join(" ") || "—";
}

function statusBadge(status: string): string {
  if (status === "running") return "bg-emerald-100 text-emerald-800";
  if (status === "starting" || status === "stopping") return "bg-amber-100 text-amber-800";
  if (status === "failed") return "bg-red-100 text-red-800";
  return "bg-slate-100 text-slate-700";
}

export default function DiagnosePage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState("");
  const [caps, setCaps] = useState<MonitorCapabilities | null>(null);
  const [mode, setMode] = useState<"managed" | "attached">("managed");
  const [baseUrl, setBaseUrl] = useState("");
  const [sources, setSources] = useState<MonitorSourceName[]>(["source_change", "backend_log", "http_exchange", "browser"]);
  const [sessions, setSessions] = useState<MonitorSession[]>([]);
  const [selectedSession, setSelectedSession] = useState<string>("");
  const [events, setEvents] = useState<MonitorEvent[]>([]);
  const [droppedEvents, setDroppedEvents] = useState(0);
  const [staleSurfaces, setStaleSurfaces] = useState<StaleSurface[]>([]);
  const [typeFilter, setTypeFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [corrFilter, setCorrFilter] = useState("");
  const [textFilter, setTextFilter] = useState("");
  const [streamStatus, setStreamStatus] = useState<"connecting" | "connected" | "reconnecting" | "unavailable">("connecting");
  const [retryToken, setRetryToken] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const sourceRefObj = useRef<EventSource | null>(null);

  const refreshSessions = useCallback(async (pid: string) => {
    if (!pid) return;
    const res = await listMonitorSessions(pid);
    setSessions(res.items);
  }, []);

  const refreshStale = useCallback(async (pid: string) => {
    if (!pid) {
      setStaleSurfaces([]);
      return;
    }
    const res = await listStaleSurfaces(pid);
    setStaleSurfaces(res.items);
  }, []);

  const refreshEvents = useCallback(async (pid: string, sid: string) => {
    if (!pid) return;
    const res = await listMonitorEvents({
      project_id: pid,
      monitoring_id: sid || undefined,
      limit: 500,
    });
    setEvents(res.items);
    setDroppedEvents(res.dropped_events);
  }, []);

  useEffect(() => {
    listProjects()
      .then((res) => {
        setProjects(res.items);
        if (res.items.length > 0) setProjectId((prev) => prev || res.items[0].id);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!projectId) {
      setCaps(null);
      return;
    }
    setSelectedSession("");
    setError(null);
    getMonitorCapabilities(projectId)
      .then((c) => {
        setCaps(c);
        setSources((prev) => {
          const allowed = c.sources[mode] || [];
          const kept = prev.filter((s) => allowed.includes(s));
          return kept.length > 0 ? kept : allowed;
        });
      })
      .catch((e: Error) => setError(e.message));
    refreshSessions(projectId).catch((e: Error) => setError(e.message));
    refreshStale(projectId).catch((e: Error) => setError(e.message));
  }, [projectId, mode, refreshSessions, refreshStale]);

  useEffect(() => {
    if (!projectId) return;
    refreshEvents(projectId, selectedSession).catch(() => undefined);
  }, [projectId, selectedSession, refreshEvents]);

  useEffect(() => {
    if (!projectId) return;
    const t = setInterval(() => {
      refreshSessions(projectId).catch(() => undefined);
      refreshStale(projectId).catch(() => undefined);
    }, 3000);
    return () => clearInterval(t);
  }, [projectId, refreshSessions, refreshStale]);

  // SSE live stream
  useEffect(() => {
    if (!projectId) return;
    let cancelled = false;
    setStreamStatus("connecting");
    void ensureSession()
      .then(() => {
        if (cancelled) return;
        const q = new URLSearchParams({ project_id: projectId });
        if (selectedSession) q.set("monitoring_id", selectedSession);
        const es = new EventSource(`${API_BASE}/api/monitoring/stream?${q.toString()}`, { withCredentials: true });
        sourceRefObj.current = es;
        es.onopen = () => {
          setStreamStatus("connected");
        };
        es.onerror = () => {
          setStreamStatus(es.readyState === EventSource.CLOSED ? "unavailable" : "reconnecting");
        };
        const onEvent = (e: MessageEvent) => {
          try {
            const data = JSON.parse(e.data) as MonitorEvent;
            if (!data.id) return;
            setEvents((prev) => {
              if (prev.some((x) => x.id === data.id)) return prev;
              return [...prev.slice(-499), data];
            });
          } catch {
            // ignore malformed SSE payloads
          }
        };
        const onStatus = (e: MessageEvent) => {
          try {
            const data = JSON.parse(e.data) as { monitoring_id?: string; status?: string; error?: string | null };
            if (!data.monitoring_id || !data.status) return;
            setSessions((prev) =>
              prev.map((s) =>
                s.monitoring_id === data.monitoring_id
                  ? { ...s, status: data.status || s.status, error: data.error ?? s.error }
                  : s,
              ),
            );
            if (projectId) {
              refreshSessions(projectId).catch(() => undefined);
            }
          } catch {
            // ignore
          }
        };
        es.addEventListener("monitoring", onEvent as EventListener);
        es.addEventListener("monitoring_status", onStatus as EventListener);
      })
      .catch(() => {
        if (!cancelled) setStreamStatus("unavailable");
      });
    return () => {
      cancelled = true;
      sourceRefObj.current?.close();
      sourceRefObj.current = null;
    };
  }, [projectId, selectedSession, retryToken]);

  // Drop counter refresh from session list for the selected scope.
  useEffect(() => {
    if (selectedSession) {
      const s = sessions.find((x) => x.monitoring_id === selectedSession);
      if (s) setDroppedEvents(s.dropped_events);
    } else {
      setDroppedEvents(sessions.reduce((acc, s) => acc + (s.dropped_events || 0), 0));
    }
  }, [sessions, selectedSession]);

  const allowedSources = useMemo(() => {
    if (!caps || !caps.supports_monitor) return [];
    return caps.sources[mode] || [];
  }, [caps, mode]);

  const toggleSource = (s: MonitorSourceName) => {
    setSources((prev) => (prev.includes(s) ? prev.filter((x) => x !== s) : [...prev, s]));
  };

  const handleMode = (m: "managed" | "attached") => {
    setMode(m);
    if (caps) {
      const allowed = caps.sources[m] || [];
      const kept = sources.filter((s) => allowed.includes(s));
      setSources(kept.length > 0 ? kept : allowed);
    }
  };

  const onStart = async () => {
    if (!projectId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await startMonitorSession({
        project_id: projectId,
        mode,
        base_url: mode === "attached" ? baseUrl : null,
        sources,
      });
      const sid = res.monitoring.monitoring_id;
      setSelectedSession(sid);
      setEvents([]);
      await refreshSessions(projectId);
      setNotice(`Monitoring session ${sid} started (${mode}).`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const onStop = async (sid: string) => {
    setBusy(true);
    setError(null);
    try {
      await stopMonitorSession(sid);
      await refreshSessions(projectId);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const onReanalyze = async () => {
    if (!projectId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await reanalyzeMonitoring(projectId);
      setStaleSurfaces(res.stale_surfaces);
      setNotice(`Re-analysis complete (${res.profile_id}); resolved ${res.resolved_stale_count} stale surface(s).`);
      await refreshStale(projectId);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const filtered = events.filter((ev) => {
    if (typeFilter && ev.event_type !== typeFilter) return false;
    if (sourceFilter && ev.source !== sourceFilter) return false;
    if (corrFilter && !(ev.correlation_id || "").includes(corrFilter)) return false;
    if (textFilter && !JSON.stringify(ev).toLowerCase().includes(textFilter.toLowerCase())) return false;
    return true;
  });

  const canStart =
    !busy &&
    Boolean(projectId) &&
    Boolean(caps?.supports_monitor) &&
    sources.length > 0 &&
    (mode === "managed" || baseUrl.trim().length > 0);

  return (
    <Shell title="Diagnose" description="Development-time monitoring: source edits, backend logs, HTTP exchanges, and browser errors in one stream.">
      {error ? (
        <div className="mb-4 rounded border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</div>
      ) : null}
      {notice ? (
        <div className="mb-4 rounded border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</div>
      ) : null}

      <div className="mb-4 grid gap-4 lg:grid-cols-2">
        <div className="rounded border border-slate-200 bg-white p-4">
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <label className="text-sm font-medium" htmlFor="diagnose-project">Project</label>
            <select
              id="diagnose-project"
              className="rounded border border-slate-300 px-3 py-1.5 text-sm"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
            >
              {projects.length === 0 ? <option value="">No projects connected</option> : null}
              {projects.map((p) => (
                <option key={p.id} value={p.id}>{p.name} ({p.adapter_id})</option>
              ))}
            </select>
            <span className="rounded bg-slate-100 px-2 py-1 text-xs">stream: {streamStatus}</span>
          </div>

          {caps && !caps.supports_monitor ? (
            <p className="mb-3 text-sm text-red-700">Monitoring is not supported: {caps.reason || `adapter '${caps.adapter_id}' lacks capability 'monitor'`}.</p>
          ) : caps?.reason ? (
            <p className="mb-3 text-xs text-amber-800">{caps.reason}</p>
          ) : null}

          <div className="mb-3 flex items-center gap-4 text-sm">
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={mode === "managed"} onChange={() => handleMode("managed")} />
              Managed (sandboxed)
            </label>
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={mode === "attached"} onChange={() => handleMode("attached")} />
              Attach to running app
            </label>
          </div>

          {mode === "attached" ? (
            <div className="mb-3">
              <label className="block text-xs text-slate-600 mb-1" htmlFor="diagnose-base-url">Loopback base URL (e.g. http://127.0.0.1:PORT)</label>
              <input
                id="diagnose-base-url"
                className="w-full rounded border border-slate-300 px-3 py-1.5 text-sm font-mono"
                placeholder="http://127.0.0.1:..."
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
              />
            </div>
          ) : (
            <p className="mb-3 text-xs text-slate-500">
              Starts an isolated snapshot copy of the app in bwrap on a free loopback port. Source edits in your working tree are watched and flagged stale.
            </p>
          )}

          <div className="mb-4 grid grid-cols-2 gap-2 text-sm">
            {SOURCE_LABELS.map((s) => {
              const supported = allowedSources.includes(s.key);
              return (
                <label key={s.key} className={`flex items-center gap-2 ${!supported ? "text-slate-400" : ""}`} title={!supported ? (s.key === "backend_log" && mode === "attached" ? "Backend stdout/stderr is only available in managed mode" : "Not supported by adapter capabilities") : undefined}>
                  <input
                    type="checkbox"
                    checked={sources.includes(s.key)}
                    disabled={!supported}
                    onChange={() => toggleSource(s.key)}
                  />
                  {s.label}
                </label>
              );
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!canStart}
              onClick={onStart}
              className="rounded bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {mode === "managed" ? "Start monitoring" : "Attach"}
            </button>
            <button
              type="button"
              onClick={() => setRetryToken((n) => n + 1)}
              className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-50"
            >
              Reconnect stream
            </button>
            {selectedSession ? (
              <button
                type="button"
                onClick={() => { setSelectedSession(""); setEvents([]); }}
                className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-50"
              >
                Show all sessions
              </button>
            ) : null}
          </div>
        </div>

        <div className="rounded border border-slate-200 bg-white p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-sm font-semibold">Stale surfaces &amp; re-analysis</h2>
            <button
              type="button"
              disabled={busy || !projectId}
              onClick={onReanalyze}
              className="rounded bg-slate-900 px-3 py-1.5 text-xs text-white hover:bg-slate-800 disabled:opacity-50"
            >
              Re-analyze project
            </button>
          </div>
          {staleSurfaces.length === 0 ? (
            <p className="text-xs text-slate-500">No stale surfaces. Editing indexed source files during a session marks affected surfaces here.</p>
          ) : (
            <ul className="max-h-64 space-y-1.5 overflow-auto text-xs">
              {staleSurfaces.map((s) => (
                <li key={s.surface_id} className="rounded bg-amber-50 border border-amber-100 px-2 py-1.5">
                  <span className="font-mono">{s.method || s.kind || "surface"} {s.path || s.name || ""}</span>
                  <span className="ml-2 text-slate-600">in <code>{s.rel_path}</code> ({s.reason})</span>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-3 text-xs text-slate-500">
            Re-analyze refreshes the source/surface index and resolves stale flags. Your project files are never modified by monitoring.
          </p>
        </div>
      </div>

      <div className="mb-4 rounded border border-slate-200 bg-white overflow-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600">
            <tr>
              {["Monitoring ID", "Mode", "Status", "Target", "Sources", "Dropped", "Persisted", "Actions"].map((h) => (
                <th key={h} className="text-left px-3 py-2 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sessions.length === 0 ? (
              <tr><td className="px-3 py-4 text-slate-500" colSpan={8}>No monitoring sessions for this project yet.</td></tr>
            ) : sessions.map((s) => (
              <tr key={s.monitoring_id} className={`border-t border-slate-100 align-top ${selectedSession === s.monitoring_id ? "bg-slate-50" : ""}`}>
                <td className="px-3 py-2 font-mono">{s.monitoring_id}</td>
                <td className="px-3 py-2">{s.mode}</td>
                <td className="px-3 py-2">
                  <span className={`rounded px-1.5 py-0.5 ${statusBadge(s.status)}`}>{s.status}</span>
                  {s.error ? <div className="mt-1 text-red-700 max-w-xs break-words">{s.error}</div> : null}
                </td>
                <td className="px-3 py-2 font-mono text-[11px]">{s.base_url || (s.port ? `port ${s.port}` : "—")}</td>
                <td className="px-3 py-2">{s.sources.join(", ")}</td>
                <td className="px-3 py-2">{s.dropped_events}</td>
                <td className="px-3 py-2">{s.persisted_events}</td>
                <td className="px-3 py-2 space-x-2 whitespace-nowrap">
                  <button
                    type="button"
                    className="rounded border border-slate-300 px-2 py-1 hover:bg-slate-50"
                    onClick={() => setSelectedSession(s.monitoring_id)}
                  >
                    View
                  </button>
                  {s.status === "starting" || s.status === "running" ? (
                    <button
                      type="button"
                      disabled={busy}
                      className="rounded border border-red-300 text-red-700 px-2 py-1 hover:bg-red-50"
                      onClick={() => onStop(s.monitoring_id)}
                    >
                      Stop
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
        <span className="rounded bg-slate-100 px-2 py-1">dropped_events: <strong>{droppedEvents}</strong></span>
        <span className="rounded bg-slate-100 px-2 py-1">showing: {filtered.length} / {events.length}</span>
        <select className="rounded border border-slate-300 px-2 py-1.5" value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
          <option value="">All event types</option>
          {EVENT_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        <select className="rounded border border-slate-300 px-2 py-1.5" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
          <option value="">All sources</option>
          {["browser", "api", "backend", "system"].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <input
          className="rounded border border-slate-300 px-2 py-1.5 font-mono"
          placeholder="correlation_id..."
          value={corrFilter}
          onChange={(e) => setCorrFilter(e.target.value)}
        />
        <input
          className="ml-auto rounded border border-slate-300 px-2 py-1.5 w-64"
          placeholder="Search message / payload..."
          value={textFilter}
          onChange={(e) => setTextFilter(e.target.value)}
        />
      </div>

      <div className="rounded border border-slate-200 bg-white overflow-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600">
            <tr>
              {["Timestamp", "Type", "Source", "Severity", "Correlation ID", "Message", "Source reference", "Payload"].map((h) => (
                <th key={h} className="text-left px-3 py-2 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr><td className="px-3 py-6 text-slate-500" colSpan={8}>No matching monitoring events yet. Start a session or attach to a running loopback app.</td></tr>
            ) : filtered.map((ev) => (
              <tr key={ev.id} className="border-t border-slate-100 align-top">
                <td className="px-3 py-2 font-mono text-[11px] whitespace-nowrap">{ev.ts || "—"}</td>
                <td className="px-3 py-2 whitespace-nowrap">{ev.event_type || "—"}</td>
                <td className="px-3 py-2">{ev.source || "—"}</td>
                <td className="px-3 py-2">{ev.severity || "—"}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{ev.correlation_id || "—"}</td>
                <td className="px-3 py-2 max-w-md break-words">{ev.message || "—"}</td>
                <td className="px-3 py-2 font-mono text-[11px] max-w-xs break-words">{sourceRef(ev)}</td>
                <td className="px-3 py-2">
                  <details>
                    <summary className="cursor-pointer text-slate-600">details</summary>
                    <pre className="mt-1 max-w-lg overflow-auto rounded bg-slate-50 p-2 text-[11px]">{JSON.stringify(ev.payload || {}, null, 2)}</pre>
                    {ev.stack_trace ? <pre className="mt-1 max-w-lg overflow-auto rounded bg-slate-50 p-2 text-[11px]">{ev.stack_trace}</pre> : null}
                  </details>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-xs text-slate-500">SSE endpoint: <code>/api/monitoring/stream</code>. All events are redacted server-side before persistence and streaming.</p>
    </Shell>
  );
}
