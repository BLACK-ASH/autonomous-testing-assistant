import { Shell } from "@/components/Shell";

export default function OverviewPage() {
  return (
    <Shell title="Overview" description="Health, recent runs, and defect-localization summary.">
      <div className="grid gap-4 md:grid-cols-3">
        {["Connected Projects", "Recent Executions", "Open Findings"].map((label) => (
          <div key={label} className="rounded border border-slate-200 bg-white p-4">
            <div className="text-sm text-slate-500">{label}</div>
            <div className="text-2xl font-semibold mt-2">—</div>
            <div className="text-xs text-slate-400 mt-1">Phase 0 placeholder</div>
          </div>
        ))}
      </div>
      <div className="mt-6 rounded border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
        Phase 0 foundation: UI shell, API health, SSE live logs, SQLite/logging scaffolding. No project
        analysis or execution yet.
      </div>
    </Shell>
  );
}
