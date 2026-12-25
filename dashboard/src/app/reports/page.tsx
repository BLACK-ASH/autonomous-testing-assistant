"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import {
  API_BASE,
  createReports,
  getExecutionDetail,
  listHistory,
  listReports,
  type HistoryItem,
  type ReportRecord,
} from "@/lib/api";

const FORMATS = ["json", "html", "csv"] as const;
type Format = (typeof FORMATS)[number];

function ReportsContent() {
  const params = useSearchParams();
  const [executions, setExecutions] = useState<HistoryItem[]>([]);
  const [executionId, setExecutionId] = useState(params.get("execution") || "");
  const [formats, setFormats] = useState<Format[]>([...FORMATS]);
  const [reports, setReports] = useState<ReportRecord[]>([]);
  const [detail, setDetail] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async (eid: string) => {
    const [list, det] = await Promise.all([
      listReports(eid || undefined),
      eid ? getExecutionDetail(eid).then((d) => d.execution as unknown as Record<string, unknown>) : Promise.resolve(null),
    ]);
    setReports(list.reports);
    setDetail(det);
  }, []);

  useEffect(() => {
    listHistory({ limit: 100 })
      .then((d) => {
        setExecutions(d.items);
        if (!executionId && d.items[0]) setExecutionId(d.items[0].id);
      })
      .catch((e: Error) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!executionId) return;
    refresh(executionId).catch((e: Error) => setError(e.message));
  }, [executionId, refresh]);

  const toggle = (fmt: Format) => {
    setFormats((prev) => (prev.includes(fmt) ? prev.filter((f) => f !== fmt) : [...prev, fmt]));
  };

  const generate = async () => {
    if (!executionId || !formats.length) return;
    setBusy(true);
    try {
      await createReports(executionId, formats);
      await refresh(executionId);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const missing = detail?.missing_evidence;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end gap-3 rounded border border-slate-200 bg-white p-4">
        <label className="text-xs text-slate-600">
          Execution
          <select className="mt-1 block max-w-md rounded border border-slate-300 px-2 py-1 font-mono text-xs" value={executionId} onChange={(e) => setExecutionId(e.target.value)}>
            <option value="">Select an execution</option>
            {executions.map((ex) => <option key={ex.id} value={ex.id}>{ex.id} · {ex.status} · {ex.started_at}</option>)}
          </select>
        </label>
        <div className="text-xs text-slate-600">
          Formats
          <div className="mt-1 flex gap-3">
            {FORMATS.map((fmt) => (
              <label key={fmt} className="flex items-center gap-1">
                <input type="checkbox" checked={formats.includes(fmt)} onChange={() => toggle(fmt)} />
                {fmt}
              </label>
            ))}
          </div>
        </div>
        <button className="rounded bg-slate-800 px-3 py-1.5 text-sm text-white disabled:opacity-50" onClick={() => void generate()} disabled={!executionId || !formats.length || busy}>
          {busy ? "Generating…" : "Generate redacted bundle"}
        </button>
      </div>

      {error && <div className="rounded border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
      {Array.isArray(missing) && missing.length > 0 && (
        <div className="rounded border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
          Missing evidence: {missing.join(", ")}
        </div>
      )}

      <div className="overflow-x-auto rounded border border-slate-200 bg-white">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
            <tr><th className="p-3">Report</th><th className="p-3">Format</th><th className="p-3">Created</th><th className="p-3">Size</th><th className="p-3">SHA-256</th><th className="p-3">Download</th></tr>
          </thead>
          <tbody>
            {reports.map((r) => (
              <tr key={r.id} className="border-b border-slate-100 last:border-0">
                <td className="p-3 font-mono text-xs">{r.id}</td>
                <td className="p-3 uppercase text-xs">{r.format}</td>
                <td className="p-3 text-xs text-slate-600">{r.created_at}</td>
                <td className="p-3 text-xs text-slate-600">{r.size_bytes} B</td>
                <td className="p-3 font-mono text-xs text-slate-500">{String(r.sha256).slice(0, 16)}…</td>
                <td className="p-3 text-xs">
                  <a className="text-sky-700 hover:underline" href={`${API_BASE}${r.download_url}`} target="_blank" rel="noreferrer">Download</a>
                </td>
              </tr>
            ))}
            {!reports.length && <tr><td colSpan={6} className="p-6 text-center text-slate-500">No exported bundles yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function Page() {
  return (
    <Shell title="Reports" description="Generate/export JSON/HTML/CSV evidence bundles.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading reports…</div>}>
        <ReportsContent />
      </Suspense>
    </Shell>
  );
}
