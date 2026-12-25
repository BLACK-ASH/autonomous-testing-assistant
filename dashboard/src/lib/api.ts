export const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8100";

export type Project = {
  id: string;
  name: string;
  root_path: string;
  adapter_id: string;
  status: string;
  config: Record<string, unknown>;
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
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(init?.headers || {}),
    },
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
  return request("/api/projects", { method: "POST", body: JSON.stringify({ ...input, adapter_id: "mern" }) });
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

export async function listErrors(params: { execution_id?: string; project_id?: string } = {}): Promise<{ items: EvidenceItem[] }> {
  const query = new URLSearchParams();
  if (params.execution_id) query.set("execution_id", params.execution_id);
  if (params.project_id) query.set("project_id", params.project_id);
  const suffix = query.toString() ? `?${query.toString()}` : "";
  return request(`/api/errors${suffix}`);
}
