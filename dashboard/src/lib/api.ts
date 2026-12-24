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
