"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { computeLocalization, getLocalization, type Localization, type Suspect } from "@/lib/api";

function LocalizationContent() {
  const params = useSearchParams();
  const [executionId, setExecutionId] = useState(params.get("execution") || "");
  const [data, setData] = useState<Localization | null>(null);
  const [selected, setSelected] = useState<Suspect | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function load(id: string, recompute = false) {
    if (!id) return;
    setBusy(true);
    setError(null);
    try {
      const res = recompute ? await computeLocalization(id) : await getLocalization(id);
      setData(res.localization);
      setSelected(res.localization.suspects[0] || null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load localization");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (executionId) void load(executionId, false);
  }, [executionId]);

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-3 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Execution ID</div>
          <input className="rounded border border-slate-300 px-3 py-2 w-80 font-mono" value={executionId} onChange={(e) => setExecutionId(e.target.value)} placeholder="exe_..." />
        </label>
        <button disabled={!executionId || busy} onClick={() => void load(executionId, false)} className="rounded bg-slate-900 px-3 py-2 text-sm text-white disabled:opacity-50">Load</button>
        <button disabled={!executionId || busy} onClick={() => void load(executionId, true)} className="rounded border border-slate-300 px-3 py-2 text-sm text-slate-700 disabled:opacity-50">Recompute</button>
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}

      {data ? (
        <div className="mb-4 rounded border border-slate-200 bg-white p-4 text-sm text-slate-700">
          <div><span className="text-slate-500">Status:</span> {data.run.status} · <span className="text-slate-500">alpha:</span> {String(data.run.alpha)} · <span className="text-slate-500">suspects:</span> {data.suspects.length} · <span className="text-slate-500">correlations:</span> {data.correlations.length}</div>
          <div className="text-xs text-slate-500 mt-1">Scores are evidence-based rankings (not proof). {String((data.run.summary as Record<string, unknown> | undefined)?.note || "")}</div>
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Ranked suspects</h2>
          <div className="max-h-[32rem] overflow-auto text-xs">
            <table className="w-full">
              <thead><tr className="text-left text-slate-500"><th className="py-1 pr-2">#</th><th className="py-1 pr-2">Score</th><th className="py-1 pr-2">Confidence</th><th className="py-1">Location</th></tr></thead>
              <tbody>
                {data?.suspects.map((s) => (
                  <tr key={s.id} onClick={() => setSelected(s)} className={`border-t border-slate-100 cursor-pointer ${selected?.id === s.id ? "bg-slate-50" : ""}`}>
                    <td className="py-1 pr-2 font-mono">{s.rank}</td>
                    <td className="py-1 pr-2 font-mono">{s.score.toFixed(3)}</td>
                    <td className="py-1 pr-2">{s.confidence}</td>
                    <td className="py-1 font-mono">{s.file_path}:{s.line_start ?? "?"} {s.symbol_name ? `(${s.symbol_name})` : ""}</td>
                  </tr>
                ))}
                {!data?.suspects.length ? <tr><td className="py-3 text-slate-500" colSpan={4}>No suspects yet. Load an execution with evidence.</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>

        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Explanation and evidence</h2>
          {selected ? (
            <div className="space-y-3 text-sm">
              <div><span className="text-slate-500">Location:</span> <span className="font-mono">{selected.file_path}:{selected.line_start ?? "?"}-{selected.line_end ?? "?"}</span></div>
              <div><span className="text-slate-500">Symbol:</span> <span className="font-mono">{selected.symbol_name || "—"}</span></div>
              <div>
                <div className="text-slate-500 mb-1">Score breakdown</div>
                <pre className="rounded bg-slate-50 p-3 text-xs overflow-auto max-h-40">{JSON.stringify(selected.score_components, null, 2)}</pre>
              </div>
              <div>
                <div className="text-slate-500 mb-1">Baselines</div>
                <pre className="rounded bg-slate-50 p-3 text-xs overflow-auto max-h-32">{JSON.stringify(selected.baseline_scores, null, 2)}</pre>
              </div>
              <div>
                <div className="text-slate-500 mb-1">Explanation</div>
                <div className="rounded bg-slate-50 p-3 text-xs whitespace-pre-wrap">{selected.explanation_text}</div>
              </div>
              <div>
                <div className="text-slate-500 mb-1">Evidence links</div>
                <div className="flex flex-wrap gap-2 text-xs">
                  {selected.evidence_links.map((id) => (
                    <Link key={id} className="font-mono underline" href={`/errors?execution=${encodeURIComponent(data?.execution_id || "")}`}>{id}</Link>
                  ))}
                  {!selected.evidence_links.length ? <span className="text-slate-500">No direct evidence links.</span> : null}
                </div>
              </div>
              <div>
                <div className="text-slate-500 mb-1">Read-only source snippet</div>
                <pre className="rounded bg-slate-50 p-3 text-xs overflow-auto max-h-56">{selected.snippet && "lines" in selected.snippet ? selected.snippet.lines.map((l) => `${String(l.line).padStart(4, " ")}  ${l.text}`).join("\n") : "No snippet available (unresolved or missing source file)."}</pre>
              </div>
            </div>
          ) : <div className="text-sm text-slate-500">Select a suspect.</div>}
        </div>
      </div>

      {data?.correlations?.length ? (
        <div className="mt-4 rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Correlations</h2>
          <div className="max-h-72 overflow-auto text-xs">
            <table className="w-full">
              <thead><tr className="text-left text-slate-500"><th className="py-1 pr-2">Kind</th><th className="py-1 pr-2">Confidence</th><th className="py-1 pr-2">Evidence</th><th className="py-1">Summary</th></tr></thead>
              <tbody>
                {data.correlations.map((c) => (
                  <tr key={c.id} className="border-t border-slate-100 align-top">
                    <td className="py-1 pr-2 font-mono">{c.kind}</td>
                    <td className="py-1 pr-2 font-mono">{c.confidence.toFixed(2)}</td>
                    <td className="py-1 pr-2 font-mono">{c.evidence_id || "—"}</td>
                    <td className="py-1">{c.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </>
  );
}

export default function Page() {
  return (
    <Shell title="Fault Localization" description="Ranked suspicious locations with explainable evidence links (read-only).">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading localization...</div>}>
        <LocalizationContent />
      </Suspense>
    </Shell>
  );
}
