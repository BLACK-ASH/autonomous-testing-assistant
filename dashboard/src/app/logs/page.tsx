"use client";

import { useEffect, useRef, useState } from "react";
import { Shell } from "@/components/Shell";
import { API_BASE, ensureSession } from "@/lib/api";

type LogEvent = {
  timestamp?: string;
  severity?: string;
  component?: string;
  log_scope?: string;
  project_id?: string | null;
  execution_id?: string | null;
  test_id?: string | null;
  correlation_id?: string | null;
  message?: string;
  event?: string;
};

export default function LiveLogsPage() {
  const [events, setEvents] = useState<LogEvent[]>([]);
  const [status, setStatus] = useState<"disconnected" | "connecting" | "connected" | "reconnecting" | "unavailable">("disconnected");
  const [filter, setFilter] = useState("");
  const [retryToken, setRetryToken] = useState(0);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const sourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    let cancelled = false;
    setStatus("connecting");
    setErrorMessage(null);
    void ensureSession()
      .then(() => {
        if (cancelled) return;
        const es = new EventSource(`${API_BASE}/api/logs/stream`, { withCredentials: true });
        sourceRef.current = es;

        es.onopen = () => {
          setStatus("connected");
          setErrorMessage(null);
        };
        es.onerror = () => {
          // EventSource retries automatically; show actionable state.
          if (es.readyState === EventSource.CLOSED) {
            setStatus("unavailable");
            setErrorMessage("Backend unavailable. Check API is running on the configured port, then retry.");
          } else {
            setStatus("reconnecting");
            setErrorMessage("Connection lost. Retrying automatically...");
          }
        };
        const onEvent = (e: MessageEvent) => {
          try {
            const data = JSON.parse(e.data) as LogEvent;
            setEvents((prev) => [...prev.slice(-499), data]);
          } catch {
            // ignore malformed lines
          }
        };
        es.addEventListener("log", onEvent as EventListener);
        es.addEventListener("system", onEvent as EventListener);
      })
      .catch(() => {
        if (!cancelled) {
          setStatus("unavailable");
          setErrorMessage("Backend unavailable. Check API is running on the configured port, then retry.");
        }
      });

    return () => {
      cancelled = true;
      sourceRef.current?.close();
      sourceRef.current = null;
      setStatus("disconnected");
    };
  }, [retryToken]);

  const filtered = events.filter((e) => {
    if (!filter) return true;
    const hay = JSON.stringify(e).toLowerCase();
    return hay.includes(filter.toLowerCase());
  });

  return (
    <Shell title="Live System Logs" description="Streaming structured logs (SSE). Filterable; secrets redacted server-side.">
      <div className="mb-4 flex items-center gap-3 text-sm">
        <span className="rounded bg-slate-100 px-2 py-1">status: {status}</span>
        <span className="rounded bg-slate-100 px-2 py-1">events: {filtered.length}</span>
        <button
          type="button"
          className="rounded border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-50"
          onClick={() => setRetryToken((n) => n + 1)}
        >
          Retry connection
        </button>
        <input
          className="ml-auto rounded border border-slate-300 px-3 py-1.5 text-sm w-80"
          placeholder="Filter (component, message, id...)"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      </div>
      {errorMessage ? (
        <div className={`mb-4 rounded border p-3 text-sm ${status === "unavailable" ? "border-red-200 bg-red-50 text-red-800" : "border-amber-200 bg-amber-50 text-amber-900"}`}>
          {errorMessage}
        </div>
      ) : null}
      <div className="rounded border border-slate-200 bg-white overflow-auto">
        <table className="w-full text-xs">
          <thead className="bg-slate-50 text-slate-600">
            <tr>
              { ["severity","component","scope","correlation","execution","message"].map((h) => (
                <th key={h} className="text-left px-3 py-2 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr><td className="px-3 py-6 text-slate-500" colSpan={6}>No events yet. Start backend and emit a log.</td></tr>
            ) : filtered.map((e, i) => (
              <tr key={i} className="border-t border-slate-100 align-top">
                <td className="px-3 py-2">{e.severity || "INFO"}</td>
                <td className="px-3 py-2">{e.component || "—"}</td>
                <td className="px-3 py-2">{e.log_scope || "system"}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{e.correlation_id || "—"}</td>
                <td className="px-3 py-2 font-mono text-[11px]">{e.execution_id || "—"}</td>
                <td className="px-3 py-2">{e.message || e.event || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-3 text-xs text-slate-500">API base: {API_BASE}. SSE endpoint: <code>/api/logs/stream</code>.</p>
    </Shell>
  );
}
