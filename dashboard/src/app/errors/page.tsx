"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Shell } from "@/components/Shell";
import { API_BASE, listErrors, type Correlation, type EvidenceItem } from "@/lib/api";

function ErrorExplorerContent() {
  const params = useSearchParams();
  const [executionId, setExecutionId] = useState(params.get("execution") || "");
  const [items, setItems] = useState<Array<EvidenceItem & { correlations?: Correlation[] }>>([]);
  const [selected, setSelected] = useState<(EvidenceItem & { correlations?: Correlation[] }) | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listErrors(executionId ? { execution_id: executionId, include_correlation: true } : { include_correlation: false })
      .then((d) => {
        setItems(d.items);
        setSelected(d.items[0] || null);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [executionId]);

  return (
    <>
      <div className="mb-4 flex flex-wrap gap-3 items-end">
        <label className="text-sm">
          <div className="mb-1 text-slate-600">Filter by execution ID</div>
          <input
            className="rounded border border-slate-300 px-3 py-2 w-80 font-mono"
            placeholder="exe_... (leave empty for all)"
            value={executionId}
            onChange={(e) => setExecutionId(e.target.value)}
          />
        </label>
        {executionId ? (
          <button onClick={() => setExecutionId("")} className="rounded border border-slate-300 px-3 py-2 text-sm text-slate-700">
            Clear filter
          </button>
        ) : null}
      </div>

      {error ? <div className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{error}</div> : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Errors ({items.length})</h2>
          <div className="max-h-[32rem] overflow-auto text-xs">
            <table className="w-full">
              <thead>
                <tr className="text-left text-slate-500">
                  <th className="py-1 pr-2">Source</th>
                  <th className="py-1 pr-2">Test</th>
                  <th className="py-1 pr-2">Kind</th>
                  <th className="py-1">Message</th>
                </tr>
              </thead>
              <tbody>
                {items.map((e) => (
                  <tr
                    key={e.id}
                    onClick={() => setSelected(e)}
                    className={`border-t border-slate-100 align-top cursor-pointer ${selected?.id === e.id ? "bg-slate-50" : ""}`}
                  >
                    <td className="py-1 pr-2">{e.source}</td>
                    <td className="py-1 pr-2 font-mono">{e.test_id || "—"}</td>
                    <td className="py-1 pr-2">{e.kind}</td>
                    <td className="py-1 whitespace-pre-wrap">{e.message.slice(0, 220)}</td>
                  </tr>
                ))}
                {items.length === 0 ? <tr><td className="py-3 text-slate-500" colSpan={4}>No error evidence recorded yet.</td></tr> : null}
              </tbody>
            </table>
          </div>
        </div>
        <div className="rounded border border-slate-200 bg-white p-4">
          <h2 className="font-medium mb-2">Correlated evidence</h2>
          {selected ? (
            <div className="text-sm space-y-3">
              <div><span className="text-slate-500">Execution:</span> <Link className="font-mono underline" href={`/execution?execution=${encodeURIComponent(selected.execution_id)}`}>{selected.execution_id}</Link></div>
              <div><span className="text-slate-500">Correlation ID:</span> <span className="font-mono">{selected.correlation_id}</span></div>
              <div><span className="text-slate-500">Source / kind / severity:</span> {selected.source} / {selected.kind} / {selected.severity}</div>
              <div><span className="text-slate-500">Test ID:</span> <span className="font-mono">{selected.test_id || "—"}</span></div>
              <div><span className="text-slate-500">Location:</span> <span className="font-mono">{selected.file || "—"}{selected.line ? `:${selected.line}` : ""}</span></div>
              {selected.artifact_path ? (
                <div>
                  <span className="text-slate-500">Artifact:</span>{" "}
                  <a
                    className="font-mono underline"
                    target="_blank"
                    rel="noreferrer"
                    href={`${API_BASE}/api/executions/${encodeURIComponent(selected.execution_id)}/artifacts/${selected.artifact_path}`}
                  >
                    {selected.artifact_path}
                  </a>
                </div>
              ) : null}
              <div>
                <div className="text-slate-500 mb-1">Message</div>
                <pre className="rounded bg-slate-50 p-3 text-xs whitespace-pre-wrap overflow-auto max-h-56">{selected.message}</pre>
              </div>
              {selected.stack_trace ? (
                <div>
                  <div className="text-slate-500 mb-1">Stack trace</div>
                  <pre className="rounded bg-slate-50 p-3 text-xs whitespace-pre-wrap overflow-auto max-h-56">{selected.stack_trace}</pre>
                </div>
              ) : null}
              {selected.frames.length ? (
                <div>
                  <div className="text-slate-500 mb-1">Parsed frames</div>
                  <div className="font-mono text-xs space-y-1">
                    {selected.frames.map((f, i) => (
                      <div key={i}>{String(f.function || "?")} — {String(f.file || "")}:{String(f.line || "")}</div>
                    ))}
                  </div>
                </div>
              ) : null}
              {executionId && selected.correlations?.length ? (
                <div>
                  <div className="text-slate-500 mb-1">Correlations</div>
                  <div className="space-y-2 text-xs">
                    {selected.correlations.map((c) => (
                      <div key={c.id} className="rounded bg-slate-50 p-2">
                        <div className="font-mono">{c.kind} ({c.confidence.toFixed(2)})</div>
                        <div>{c.summary}</div>
                      </div>
                    ))}
                  </div>
                  <div className="mt-2"><Link className="underline text-xs" href={`/localization?execution=${encodeURIComponent(executionId)}`}>Open fault localization</Link></div>
                </div>
              ) : executionId ? (
                <div className="text-xs text-slate-500">No correlations loaded for this evidence. <Link className="underline" href={`/localization?execution=${encodeURIComponent(executionId)}`}>Open fault localization</Link></div>
              ) : null}
            </div>
          ) : <div className="text-sm text-slate-500">Select an error to inspect its evidence.</div>}
        </div>
      </div>
    </>
  );
}

export default function Page() {
  return (
    <Shell title="Error Explorer" description="Failures with console/network/API/backend evidence and stack traces.">
      <Suspense fallback={<div className="text-sm text-slate-500">Loading errors...</div>}>
        <ErrorExplorerContent />
      </Suspense>
    </Shell>
  );
}
