// Typed client for the gateway's admin API (src/promptsmith/api/admin.py).

export type Health = "ok" | "warn" | "bad" | "idle";

export interface AgentSummary {
  id: string;
  description: string;
  versions: { version: string; share: number }[];
  calls: number;
  pass_rate: number | null;
  health: Health;
  rollout: { version: string; percent: number } | null;
  approvals_waiting: number;
}

export interface Version {
  version: string;
  system_prompt?: string;
  model?: string;
  temperature?: number;
  max_tokens?: number;
  share: number;
}

export interface Check {
  kind: "automatic" | "ai_reviewer";
  metric?: string;
  op?: string;
  value?: number;
  key?: string;
  label: string;
  unit?: string;
  good?: string;
  help?: string;
  calls: number;
  pass_rate: number | null;
}

export interface RolloutEvent { event: string; detail: Record<string, unknown>; at: string }

export interface Rollout {
  id: number;
  version: string;
  trusted: string;
  steps: number[];
  percent: number;
  status: "active" | "rolled_back" | "completed";
  started_at: string;
  step_started_at: string;
  events: RolloutEvent[];
}

export interface Approval {
  id: number;
  rollout_id: number;
  flag_key: string;
  version: string;
  from_percent: number;
  to_percent: number;
  pass_rate: number;
  calls: number;
  status: string;
  created_at: string;
  agent?: string;
}

export interface CallRow {
  call_id: string;
  variant: string;
  agent_id: string | null;
  label: string | null;
  started_at: string;
  ended_at: string | null;
  passed: boolean | null;
  failures: string[] | null;
}

export interface AgentOverview {
  id: string;
  description: string;
  endpoint: string;
  versions: Version[];
  trusted: string;
  labels: Record<string, string>;
  window_hours: number;
  calls: number;
  pass_rate: number | null;
  health: Health;
  checks: Check[];
  version_stats: Record<string, { calls: number; pass_rate: number | null }>;
  rollout: Rollout | null;
  approval: Approval | null;
  problems: CallRow[];
}

export interface RolloutRules {
  steps: number[];
  rollback_min_calls: number;
  rollback_pass_rate: number;
  promote_min_calls: number;
  promote_pass_rate: number;
}

export interface ChecksConfig {
  judge_sample_percent: number;
  criteria: { key: string; question: string }[];
  thresholds: { metric: string; op: string; value: number }[];
  rollout: RolloutRules;
}

export interface CatalogEntry { label: string; unit: string; good: string; help: string }

export interface CallDetail {
  call_id: string;
  agent: string | null;
  user_id: string | null;
  label: string | null;
  variant: string;
  started_at: string;
  ended_at: string | null;
  end_reason: string | null;
  evaluated_at: string | null;
  passed: boolean | null;
  judged: boolean | null;
  judge_error: string | null;
  failures: string[] | null;
  metrics: { name: string; value: number; passed: boolean | null; detail: string | null }[];
  turns: {
    created_at: string;
    variant_version: string;
    flag_reason: string;
    status: number;
    ttft_ms: number | null;
    total_ms: number | null;
    user_text: string;
    response_text: string;
    finish_reason: string | null;
    error: string | null;
  }[];
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const KEY_STORAGE = "promptsmith.adminKey";

export const keyStore = {
  get(): string | null {
    try { return localStorage.getItem(KEY_STORAGE); } catch { return null; }
  },
  set(key: string) {
    try { localStorage.setItem(KEY_STORAGE, key); } catch { /* private mode: signed in for this tab only */ }
  },
  clear() {
    try { localStorage.removeItem(KEY_STORAGE); } catch { /* nothing stored */ }
  },
};

let sessionKey: string | null = keyStore.get();
let onUnauthorized: () => void = () => {};

export function setSessionKey(key: string | null, unauthorized?: () => void) {
  sessionKey = key;
  if (unauthorized) onUnauthorized = unauthorized;
}

function messageOf(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail.map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ");
    }
  }
  return fallback;
}

export async function request<T>(path: string, init: { method?: string; body?: unknown; key?: string } = {}): Promise<T> {
  const key = init.key ?? sessionKey ?? "";
  const res = await fetch(`/admin${path}`, {
    method: init.method ?? "GET",
    headers: { Authorization: `Bearer ${key}`, ...(init.body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
  });
  const text = await res.text();
  let body: unknown = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!res.ok) {
    if (res.status === 401 && init.key === undefined) onUnauthorized();
    throw new ApiError(res.status, messageOf(body, `${res.status} ${res.statusText}`));
  }
  return body as T;
}

export const api = {
  session: (key: string) => request<{ ok: boolean; prompts: boolean; calls: boolean }>("/session", { key }),
  catalog: () => request<Record<string, CatalogEntry>>("/checks-catalog"),
  agents: () => request<AgentSummary[]>("/agents"),
  createAgent: (body: { id: string; description: string; system_prompt?: string; model?: string; temperature?: number; max_tokens?: number }) =>
    request<{ id: string; endpoint: string }>("/agents", { method: "POST", body }),
  agent: (id: string) => request<AgentOverview>(`/agents/${encodeURIComponent(id)}`),
  updateAgent: (id: string, description: string) => request(`/agents/${encodeURIComponent(id)}`, { method: "PATCH", body: { description } }),
  saveVersion: (id: string, version: string, body: Omit<Version, "version" | "share">) =>
    request(`/agents/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}`, { method: "PUT", body }),
  setSplit: (id: string, shares: Record<string, number>) => request(`/agents/${encodeURIComponent(id)}/split`, { method: "PUT", body: shares }),
  setLabel: (id: string, label: string, version: string) =>
    request(`/agents/${encodeURIComponent(id)}/labels/${encodeURIComponent(label)}`, { method: "PUT", body: { version } }),
  removeLabel: (id: string, label: string) =>
    request(`/agents/${encodeURIComponent(id)}/labels/${encodeURIComponent(label)}`, { method: "DELETE" }),
  checks: (id: string) => request<ChecksConfig>(`/agents/${encodeURIComponent(id)}/checks`),
  saveChecks: (id: string, body: ChecksConfig) => request<ChecksConfig>(`/agents/${encodeURIComponent(id)}/checks`, { method: "PUT", body }),
  startRollout: (id: string, version: string) => request(`/agents/${encodeURIComponent(id)}/rollout`, { method: "POST", body: { version } }),
  stopRollout: (id: string) => request(`/agents/${encodeURIComponent(id)}/rollout/stop`, { method: "POST" }),
  rollouts: (id: string) => request<Rollout[]>(`/agents/${encodeURIComponent(id)}/rollouts`),
  approvals: () => request<Approval[]>("/approvals"),
  approve: (requestId: number) => request(`/approvals/${requestId}/approve`, { method: "POST" }),
  notYet: (requestId: number) => request(`/approvals/${requestId}/not-yet`, { method: "POST" }),
  calls: (id: string, failed: boolean) => request<CallRow[]>(`/agents/${encodeURIComponent(id)}/calls?failed=${failed}&limit=50`),
  call: (callId: string) => request<CallDetail>(`/calls/${encodeURIComponent(callId)}`),
};
