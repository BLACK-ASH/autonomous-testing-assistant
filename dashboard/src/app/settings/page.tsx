import { Shell } from "@/components/Shell";
export default function Page() {
  return (
    <Shell title="Settings" description="Ports, paths, redaction, retention, runner limits (local config).">
      <div className="rounded border border-slate-200 bg-white p-6 text-sm text-slate-600">Phase 0 placeholder. Settings UI lands later; defaults: API 8100, dashboard 3100, data/ local.</div>
    </Shell>
  );
}
