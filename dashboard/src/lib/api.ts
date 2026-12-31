export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8100";

export type Project = {
  id: string;
  name: string;
  root_path: string;
  adapter_id: string;
  status: string;
  config: Record<string, unknown>;
  capabilities?: string[];
  supported?: boolean;
  unsupported_reason?: string | null;
  detection?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type AnalysisSummary = {
  profile_id: string;
  created_at: string;
  summary: Record<string, unknown>;
};

export type Analysis = {
  profile_id: string;
  created_at: string;
  summary: Record<string, unknown>;
  profile: Record<string, unknown>;
  source_files: Array<Record<string, unknown>>;
  symbols: Array<Record<string, unknown>>;
  surfaces: Array<Record<string, unknown>>;
  test_cases: Array<Record<string, unknown>>;
  capabilities?: string[];
  supported?: boolean;
  unsupported_reason?: string | null;
};

let sessionPromise: Promise<void> | null = null;

export function ensureSession(): Promise<void> {
  if (!sessionPromise) {
    sessionPromise = fetch(`${API_BASE}/api/auth/session`, {
      credentials: "include",
      cache: "no-store",
    })
      .then((res) => {
        if (!res.ok) throw new Error(`Session failed: HTTP ${res.status}`);
      })
      .catch((err: unknown) => {
        sessionPromise = null;
        throw err;
      });
  }
  return sessionPromise;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  await ensureSession();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers || {}),
    },
    credentials: "include",
    cache: "no-store",
  });
  const text = await res.text();
  const data = text ? (JSON.parse(text) as unknown) : null;
  if (!res.ok) {
    const detail = typeof data === "object" && data && "detail" in data ? String((data as { detail: unknown }).detail) : `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return data as T;
}

export async function listProjects(): Promise<{ items: Project[] }> {
  return request("/api/projects");
}

export async function createProject(input: { name?: string; root_path: string }): Promise<{ project: Project }> {
  return request("/api/projects", { method: "POST", body: JSON.stringify(input) });
}

export async function deleteProject(id: string): Promise<{ ok: boolean }> {
  return request(`/api/projects/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function analyzeProject(id: string): Promise<{ project: Project; analysis: Analysis; latest_analysis: AnalysisSummary | null }> {
  return request(`/api/projects/${encodeURIComponent(id)}/analyze`, { method: "POST", body: "{}" });
}

export async function getLatestAnalysis(id: string): Promise<{ project: Project; analysis: Analysis }> {
  return request(`/api/projects/${encodeURIComponent(id)}/analysis/latest`);
}

export type Recommendation = {
  id: string;
  test_id: string;
  kind: string;
  name: string;
  target: Record<string, unknown>;
  rationale: string;
  priority: number;
  surface_ids: string[];
  test_case_ids: string[];
  source: string;
};

export type Execution = {
  id: string;
  project_id: string;
  status: string;
  trigger: string;
  started_at: string;
  finished_at: string | null;
  config_snapshot: Record<string, unknown>;
  summary: Record<string, unknown>;
};

export type EvidenceItem = {
  id: string;
  execution_id: string;
  test_id: string | null;
  correlation_id: string;
  source: string;
  kind: string;
  severity: string;
  message: string;
  ts: string;
  file: string | null;
  line: number | null;
  stack_trace: string | null;
  frames: Array<Record<string, unknown>>;
  payload: Record<string, unknown>;
  artifact_path: string | null;
};

export type InlineTest = {
  id: string;
  test_id?: string;
  kind: string;
  name?: string;
  target?: Record<string, unknown>;
  command?: string[];
  server?: Record<string, unknown>;
  base_port?: number;
  timeout_s?: number;
  wait_ms?: number;
};

export async function listRecommendations(projectId: string): Promise<{ profile_id: string; items: Recommendation[] }> {
  return request(`/api/projects/${encodeURIComponent(projectId)}/recommendations`);
}

export async function listExecutions(projectId?: string): Promise<{ items: Execution[] }> {
  return request(projectId ? `/api/executions?project_id=${encodeURIComponent(projectId)}` : "/api/executions");
}

export async function startExecution(body: {
  project_id: string;
  test_ids?: string[];
  inline_tests?: InlineTest[];
  base_url?: string;
  server?: Record<string, unknown>;
  timeout_s?: number;
}): Promise<{ execution: Execution }> {
  return request("/api/executions", { method: "POST", body: JSON.stringify(body) });
}

export async function getExecution(id: string): Promise<{ execution: Execution }> {
  return request(`/api/executions/${encodeURIComponent(id)}`);
}

export async function cancelExecution(id: string): Promise<{ execution: Execution }> {
  return request(`/api/executions/${encodeURIComponent(id)}/cancel`, { method: "POST", body: "{}" });
}

export async function listExecutionEvidence(
  id: string,
  params: { source?: string; severity?: string } = {},
): Promise<{ items: EvidenceItem[] }> {
  const query = new URLSearchParams();
  if (params.source) query.set("source", params.source);
  if (params.severity) query.set("severity", params.severity);
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return request(`/api/executions/${encodeURIComponent(id)}/evidence${suffix}`);
}

export type Suspect = {
  id: string;
  rank: number;
  score: number;
  score_components: Record<string, unknown>;
  file_path: string;
  line_start: number | null;
  line_end: number | null;
  symbol_id: string | null;
  symbol_name: string | null;
  explanation_text: string;
  confidence: string;
  evidence_links: string[];
  baseline_scores: Record<string, unknown>;
  payload: Record<string, unknown>;
  snippet?: { file_path: string; start_line: number; end_line: number; lines: Array<{ line: number; text: string }> } | { error: string } | null;
};

export type Correlation = {
  id: string;
  execution_id: string;
  evidence_id: string | null;
  kind: string;
  confidence: number;
  summary: string;
  source_file_id: string | null;
  symbol_id: string | null;
  surface_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

export type Localization = {
  execution_id: string;
  run: { id?: string; status: string; alpha: number; profile_id?: string | null; created_at?: string; config?: Record<string, unknown>; summary?: Record<string, unknown> };
  suspects: Suspect[];
  correlations: Correlation[];
};

export async function listErrors(params: { execution_id?: string; project_id?: string; include_correlation?: boolean } = {}): Promise<{ items: Array<EvidenceItem & { correlations?: Correlation[] }> }> {
  const query = new URLSearchParams();
  if (params.execution_id) query.set("execution_id", params.execution_id);
  if (params.project_id) query.set("project_id", params.project_id);
  if (params.include_correlation) query.set("include_correlation", "true");
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return request(`/api/errors${suffix}`);
}

export async function getLocalization(executionId: string): Promise<{ localization: Localization }> {
  return request(`/api/executions/${encodeURIComponent(executionId)}/localization`);
}

export async function computeLocalization(executionId: string): Promise<{ localization: Localization }> {
  return request(`/api/executions/${encodeURIComponent(executionId)}/localization?force=true`, { method: "POST", body: "{}" });
}

export async function listCorrelations(executionId: string): Promise<{ items: Correlation[] }> {
  return request(`/api/executions/${encodeURIComponent(executionId)}/correlations`);
}

export type HistoryItem = {
  id: string;
  project_id: string;
  status: string;
  trigger: string;
  started_at: string;
  finished_at: string | null;
  tests_total: number | null;
  tests_passed: number | null;
  tests_failed: number | null;
  source_hash: string | null;
};

export type HistoryResponse = {
  items: HistoryItem[];
  total: number;
  limit: number;
  offset: number;
};

export type RegressionClassification = {
  test_id: string;
  classification: "new_fail" | "fixed" | "persistent" | "flaky_candidate";
  baseline_status: string | null;
  target_status: string | null;
  flips: number;
  sample_size: number;
  history: Array<{ execution_id: string; status: string }>;
};

export type RegressionResponse = {
  target: HistoryItem;
  baseline: HistoryItem | null;
  window: HistoryItem[];
  window_size: number;
  definitions: Record<string, string>;
  classifications: RegressionClassification[];
  counts: Record<string, number>;
  unchanged: number;
  incomplete_executions: string[];
  incomplete_tests: string[];
  evidence_complete: boolean;
  deterministic: boolean;
};

export type ExecutionDetail = Execution & {
  results: Array<Record<string, unknown>>;
  evidence_count: number;
  correlations_count: number;
  localization: Record<string, unknown> | null;
  reports: Array<Record<string, unknown>>;
};

export type PublicSettings = {
  api_host: string;
  api_port: number;
  dashboard_port: number;
  blocked_ports: number[];
  log_level: string;
  log_max_bytes: number;
  log_backup_count: number;
  redaction_extra_keys: string[];
  retention_enabled: boolean;
  retention_days: number;
  retention_max_runs: number;
  max_concurrent_executions: number;
  default_execution_timeout_s: number;
  max_execution_timeout_s: number;
  max_inline_tests: number;
  max_test_timeout_s: number;
  max_export_bytes: number;
  security: {
    loopback_only: boolean;
    saher_ports_blocked: number[];
    builtin_redaction_always_on: boolean;
    environment_only_fields: string[];
  };
};

export type ReportRecord = {
  id: string;
  format: "json" | "html" | "csv";
  size_bytes: number;
  sha256: string;
  created_at: string;
  download_url: string;
  media_type: string;
  metadata: Record<string, unknown>;
};

export async function listHistory(params: {
  project_id?: string;
  status?: string;
  trigger?: string;
  since?: string;
  until?: string;
  q?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<HistoryResponse> {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return request(`/api/history${suffix}`);
}

export async function getRegression(targetId: string, params: { base_id?: string; window?: number } = {}): Promise<RegressionResponse> {
  const query = new URLSearchParams({ target_id: targetId });
  if (params.base_id) query.set("base_id", params.base_id);
  if (params.window) query.set("window", String(params.window));
  return request(`/api/history/regression?${query.toString()}`);
}

export async function getExecutionDetail(id: string): Promise<{ execution: ExecutionDetail }> {
  return request(`/api/history/${encodeURIComponent(id)}`);
}

export async function getSettings(): Promise<PublicSettings> {
  return request("/api/settings");
}

export async function updateSettings(patch: Partial<PublicSettings>): Promise<{ settings: PublicSettings }> {
  return request("/api/settings", { method: "PUT", body: JSON.stringify(patch) });
}

export async function listReports(executionId?: string): Promise<{ reports: ReportRecord[] }> {
  return request(executionId ? `/api/reports?execution_id=${encodeURIComponent(executionId)}` : "/api/reports");
}

export async function createReports(executionId: string, formats: Array<"json" | "html" | "csv">): Promise<{ reports: ReportRecord[] }> {
  return request("/api/reports", { method: "POST", body: JSON.stringify({ execution_id: executionId, formats }) });
}

export type GeneratedSpecRow = {
  spec_id: string;
  project_id: string;
  profile_id: string | null;
  generation: string;
  kind: string;
  schema_version: string;
  status: string;
  fingerprint: string;
  spec: Record<string, unknown>;
  oracle: Record<string, unknown>;
  provenance: Record<string, unknown>;
  validation_reasons: string[];
  created_at: string;
  updated_at: string;
};

export type TestSuiteRun = {
  id: string;
  project_id: string;
  execution_id: string | null;
  action: string;
  summary: Record<string, unknown>;
  created_at: string;
};

export type TestSuiteActionResult = {
  specs: GeneratedSpecRow[];
  execution_ids?: string[];
  tests_total?: number;
  tests_passed?: number;
  tests_failed?: number;
  promoted?: number;
  rejected?: number;
  generated?: number;
  valid?: number;
  adapter?: Record<string, unknown>;
  stability?: { stable: boolean; repeats: number; spec_count: number; digest: string; reasons: string[] };
  adapter_ok?: boolean;
  adapter_reasons?: string[];
  validated?: number;
};

export async function generateTestSuite(projectId: string): Promise<TestSuiteActionResult> {
  return request("/api/test-suite/generate", { method: "POST", body: JSON.stringify({ project_id: projectId }) });
}

export async function listGeneratedSpecs(projectId: string, status?: string): Promise<{ items: GeneratedSpecRow[] }> {
  const query = new URLSearchParams({ project_id: projectId });
  if (status) query.set("status", status);
  return request(`/api/test-suite/specs?${query.toString()}`);
}

export async function validateTestSuite(projectId: string): Promise<TestSuiteActionResult> {
  return request("/api/test-suite/validate", { method: "POST", body: JSON.stringify({ project_id: projectId }) });
}

export async function promoteTestSuite(projectId: string, specIds?: string[]): Promise<TestSuiteActionResult> {
  return request("/api/test-suite/promote", { method: "POST", body: JSON.stringify({ project_id: projectId, spec_ids: specIds }) });
}

export async function executeTestSuite(projectId: string, specIds?: string[]): Promise<TestSuiteActionResult> {
  return request("/api/test-suite/execute", { method: "POST", body: JSON.stringify({ project_id: projectId, spec_ids: specIds }) });
}

export async function listTestSuiteRuns(projectId: string): Promise<{ items: TestSuiteRun[] }> {
  return request(`/api/test-suite/runs?project_id=${encodeURIComponent(projectId)}`);
}
export type MonitorSourceName = "source_change" | "backend_log" | "http_exchange" | "browser";
export type MonitorEventType = "source_change" | "backend_log" | "http_exchange" | "browser_console" | "browser_page_error";

export type MonitorCapabilities = {
  project_id: string;
  adapter_id: string;
  capabilities: string[];
  supports_monitor: boolean;
  sources: { managed: MonitorSourceName[]; attached: MonitorSourceName[] };
  reason: string | null;
};

export type MonitorSession = {
  monitoring_id: string;
  project_id: string;
  adapter_id: string;
  mode: "managed" | "attached";
  status: string;
  base_url: string | null;
  port: number | null;
  sources: string[];
  capabilities: string[];
  dropped_events: number;
  persisted_events: number;
  stats: Record<string, unknown>;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export type MonitorEvent = {
  id: string;
  schema_version?: string;
  monitoring_id?: string;
  project_id?: string;
  event_type?: MonitorEventType;
  kind?: string;
  source?: string;
  severity?: string;
  ts?: string;
  correlation_id?: string | null;
  message?: string;
  file?: string | null;
  line?: number | null;
  stack_trace?: string | null;
  payload?: Record<string, unknown>;
};

export type StaleSurface = {
  project_id: string;
  surface_id: string;
  monitoring_id?: string | null;
  rel_path: string;
  reason: string;
  marked_at: string;
  kind?: string | null;
  method?: string | null;
  path?: string | null;
  name?: string | null;
};

export async function getMonitorCapabilities(projectId: string): Promise<MonitorCapabilities> {
  return request(`/api/monitoring/capabilities?project_id=${encodeURIComponent(projectId)}`);
}

export async function listMonitorSessions(projectId?: string): Promise<{ items: MonitorSession[] }> {
  const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/api/monitoring/sessions${q}`);
}

export async function startMonitorSession(body: {
  project_id: string;
  mode: "managed" | "attached";
  base_url?: string | null;
  sources?: MonitorSourceName[];
}): Promise<{ monitoring: MonitorSession }> {
  return request("/api/monitoring/sessions", { method: "POST", body: JSON.stringify(body) });
}

export async function stopMonitorSession(monitoringId: string): Promise<{ monitoring: MonitorSession }> {
  return request(`/api/monitoring/sessions/${encodeURIComponent(monitoringId)}/stop`, { method: "POST", body: "{}" });
}

export async function listMonitorEvents(params: {
  project_id?: string;
  monitoring_id?: string;
  event_type?: string;
  source?: string;
  correlation_id?: string;
  limit?: number;
}): Promise<{ items: MonitorEvent[]; dropped_events: number }> {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== "") q.set(k, String(v));
  }
  return request(`/api/monitoring/events?${q.toString()}`);
}

export async function listStaleSurfaces(projectId: string): Promise<{ items: StaleSurface[] }> {
  return request(`/api/monitoring/stale-surfaces?project_id=${encodeURIComponent(projectId)}`);
}

export async function reanalyzeMonitoring(projectId: string): Promise<{
  ok: boolean;
  profile_id: string;
  resolved_stale_count: number;
  stale_surfaces: StaleSurface[];
}> {
  return request("/api/monitoring/reanalyze", { method: "POST", body: JSON.stringify({ project_id: projectId }) });
}
