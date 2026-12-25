"use client";

import { useEffect, useState } from "react";
import { Shell } from "@/components/Shell";
import { getSettings, updateSettings, type PublicSettings } from "@/lib/api";

type FormState = {
  api_port: string;
  dashboard_port: string;
  log_level: string;
  log_max_bytes: string;
  log_backup_count: string;
  redaction_extra_keys: string;
  retention_days: string;
  retention_max_runs: string;
  max_concurrent_executions: string;
  default_execution_timeout_s: string;
  max_execution_timeout_s: string;
  max_inline_tests: string;
  max_test_timeout_s: string;
  max_export_bytes: string;
};

const INT_FIELDS: Array<keyof FormState> = [
  "api_port", "dashboard_port", "log_max_bytes", "log_backup_count",
  "retention_days", "retention_max_runs", "max_concurrent_executions",
  "default_execution_timeout_s", "max_execution_timeout_s", "max_inline_tests",
  "max_test_timeout_s", "max_export_bytes",
];

function toForm(s: PublicSettings): FormState {
  return {
    api_port: String(s.api_port),
    dashboard_port: String(s.dashboard_port),
    log_level: s.log_level,
    log_max_bytes: String(s.log_max_bytes),
    log_backup_count: String(s.log_backup_count),
    redaction_extra_keys: s.redaction_extra_keys.join("\n"),
    retention_days: String(s.retention_days),
    retention_max_runs: String(s.retention_max_runs),
    max_concurrent_executions: String(s.max_concurrent_executions),
    default_execution_timeout_s: String(s.default_execution_timeout_s),
    max_execution_timeout_s: String(s.max_execution_timeout_s),
    max_inline_tests: String(s.max_inline_tests),
    max_test_timeout_s: String(s.max_test_timeout_s),
    max_export_bytes: String(s.max_export_bytes),
  };
}

function Field({ label, value, onChange, hint }: { label: string; value: string; onChange: (v: string) => void; hint?: string }) {
  return (
    <label className="block text-xs text-slate-600">
      {label}
      <input className="mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-sm text-slate-900" value={value} onChange={(e) => onChange(e.target.value)} />
      {hint && <span className="mt-0.5 block text-slate-400">{hint}</span>}
    </label>
  );
}

export default function Page() {
  const [settings, setSettings] = useState<PublicSettings | null>(null);
  const [form, setForm] = useState<FormState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getSettings()
      .then((s) => { setSettings(s); setForm(toForm(s)); })
      .catch((e: Error) => setError(e.message));
  }, []);

  const set = (key: keyof FormState, value: string) => {
    setForm((prev) => (prev ? { ...prev, [key]: value } : prev));
    setSaved(false);
  };

  const save = async () => {
    if (!form) return;
    setBusy(true);
    try {
      const patch: Record<string, unknown> = { log_level: form.log_level };
      for (const key of INT_FIELDS) patch[key] = Number(form[key]);
      patch.redaction_extra_keys = form.redaction_extra_keys.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
      const d = await updateSettings(patch as Partial<PublicSettings>);
      setSettings(d.settings);
      setForm(toForm(d.settings));
      setError(null);
      setSaved(true);
    } catch (e) {
      setError((e as Error).message);
      setSaved(false);
    } finally {
      setBusy(false);
    }
  };

  if (!settings || !form) {
    return <Shell title="Settings" description="Ports, paths, redaction, retention, runner limits (local config)."><div className="text-sm text-slate-500">{error || "Loading settings…"}</div></Shell>;
  }

  return (
    <div className="space-y-5">
      <div className="rounded border border-slate-200 bg-white p-4 text-xs text-slate-600">
        <div className="font-semibold text-slate-800">Protected local defaults</div>
        <div className="mt-1">
          Loopback only: <strong>{String(settings.security.loopback_only)}</strong> ({settings.api_host}) ·
          Saher blocked ports: <span className="font-mono">{settings.security.saher_ports_blocked.join(", ")}</span> ·
          Built-in redaction always on: <strong>{String(settings.security.builtin_redaction_always_on)}</strong> ·
          Retention enabled: <strong>{String(settings.retention_enabled)}</strong>
        </div>
        <div className="mt-1">Environment-only settings cannot be changed here: <span className="font-mono">{settings.security.environment_only_fields.join(", ")}</span></div>
        <div className="mt-1">Port changes take effect after restarting the local API.</div>
      </div>

      {error && <div className="rounded border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
      {saved && <div className="rounded border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-700">Settings saved and applied.</div>}

      <div className="grid gap-5 md:grid-cols-2">
        <section className="space-y-3 rounded border border-slate-200 bg-white p-4">
          <h2 className="text-sm font-semibold text-slate-800">Ports &amp; logging</h2>
          <div className="grid grid-cols-2 gap-3">
            <Field label="API port" value={form.api_port} onChange={(v) => set("api_port", v)} />
            <Field label="Dashboard port" value={form.dashboard_port} onChange={(v) => set("dashboard_port", v)} />
            <Field label="Log level" value={form.log_level} onChange={(v) => set("log_level", v)} />
            <Field label="Log max bytes" value={form.log_max_bytes} onChange={(v) => set("log_max_bytes", v)} />
            <Field label="Log backups" value={form.log_backup_count} onChange={(v) => set("log_backup_count", v)} />
          </div>
          <Field label="Extra redaction keys (one per line or comma-separated)" value={form.redaction_extra_keys} onChange={(v) => set("redaction_extra_keys", v)} hint={`Blocked ports: ${settings.blocked_ports.join(", ")}`} />
        </section>

        <section className="space-y-3 rounded border border-slate-200 bg-white p-4">
          <h2 className="text-sm font-semibold text-slate-800">Retention &amp; runner limits</h2>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Retention days" value={form.retention_days} onChange={(v) => set("retention_days", v)} />
            <Field label="Max retained runs" value={form.retention_max_runs} onChange={(v) => set("retention_max_runs", v)} />
            <Field label="Max concurrent executions" value={form.max_concurrent_executions} onChange={(v) => set("max_concurrent_executions", v)} />
            <Field label="Default timeout (s)" value={form.default_execution_timeout_s} onChange={(v) => set("default_execution_timeout_s", v)} />
            <Field label="Max execution timeout (s)" value={form.max_execution_timeout_s} onChange={(v) => set("max_execution_timeout_s", v)} />
            <Field label="Max inline tests" value={form.max_inline_tests} onChange={(v) => set("max_inline_tests", v)} />
            <Field label="Max test timeout (s)" value={form.max_test_timeout_s} onChange={(v) => set("max_test_timeout_s", v)} />
            <Field label="Max export bytes" value={form.max_export_bytes} onChange={(v) => set("max_export_bytes", v)} />
          </div>
        </section>
      </div>

      <button className="rounded bg-slate-800 px-4 py-2 text-sm text-white disabled:opacity-50" onClick={() => void save()} disabled={busy}>
        {busy ? "Saving…" : "Save settings"}
      </button>
    </div>
  );
}
