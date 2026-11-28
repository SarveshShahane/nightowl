/** Typed API client for the NightOwl backend. */

const BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${detail.slice(0, 300)}`);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export type PersonRef = {
  id: string;
  name: string;
  email?: string | null;
  org?: string | null;
  relationship?: string;
  timezone?: string;
};

export type ProjectRef = {
  id: string;
  name: string;
  status?: string;
  deadline?: string | null;
  sensitivity?: string;
};

export type Overview = {
  greeting: string;
  name: string;
  generated_at: string;
  stats: {
    messages_processed: number;
    meetings_scheduled: number;
    tasks_identified: number;
    pending_commitments: number;
    needs_attention: number;
  };
  attention: AttentionItem[];
  recent_activity: AuditEntry[];
  upcoming_meetings: Meeting[];
  commitments: Commitment[];
  workflows: Workflow[];
  controls: {
    autonomous_execution: boolean;
    kill_switch: boolean;
    pending_approvals: number;
    connected_integrations: number;
  };
};

export type AttentionItem = {
  id: string;
  kind: string;
  severity: "critical" | "high" | "normal";
  title: string;
  detail: string;
  evidence: string[];
  suggested_action?: string | null;
  href?: string | null;
  score: number;
};

export type AuditEntry = {
  id: string;
  at: string;
  actor: string;
  category: string;
  summary: string;
  detail: Record<string, unknown>;
  severity: "info" | "warning" | "error" | "critical";
  workflow_id?: string | null;
  action_id?: string | null;
};

export type Message = {
  id: string;
  source: string;
  direction: string;
  subject?: string | null;
  body: string;
  from?: PersonRef | null;
  sent_at: string;
  intent: string;
  urgency: string;
  requires_response: boolean;
  confidence: number;
  entities: Record<string, unknown>;
};

export type Conversation = {
  id: string;
  subject: string;
  state: string;
  sources: string[];
  summary?: string | null;
  open_question?: string | null;
  last_activity_at: string;
  project?: ProjectRef | null;
  participants: (PersonRef | null)[];
  messages: Message[];
};

export type Meeting = {
  id: string;
  title: string;
  starts_at?: string | null;
  ends_at?: string | null;
  timezone: string;
  status: string;
  verification_state?: string | null;
  external_provider?: string | null;
  agenda: string[];
  briefing: Record<string, unknown>;
  project?: ProjectRef | null;
  attendees: (PersonRef | null)[];
};

export type Slot = {
  starts_at: string;
  ends_at: string;
  score: number;
  reasons: string[];
  timezone: string;
};

export type CalendarData = {
  timezone: string;
  working_hours: { start: string; end: string };
  meetings: Meeting[];
  busy_blocks: { starts_at: string; ends_at: string; label: string; kind: string }[];
  suggested_slots: Slot[];
};

export type Task = {
  id: string;
  title: string;
  description?: string | null;
  status: string;
  priority: string;
  due_at?: string | null;
  blocked_by: string[];
  blocked_by_titles?: string[];
  risk?: string;
  project?: ProjectRef | null;
  owner?: PersonRef | null;
  source_kind: string;
  created_at: string;
};

export type Commitment = {
  id: string;
  direction: "user_owes" | "owed_to_user";
  description: string;
  status: string;
  deadline?: string | null;
  confidence: number;
  verification_condition?: string | null;
  counterparty?: PersonRef | null;
  project?: ProjectRef | null;
  source_kind: string;
  risk?: string;
};

export type Memory = {
  id: string;
  layer: "episodic" | "semantic" | "procedural" | "prospective";
  kind: string;
  subject: string;
  content: string;
  confidence: number;
  status: string;
  source: { kind: string; id?: string | null };
  related?: { project?: ProjectRef | null; person?: PersonRef | null };
  tags: string[];
  last_verified_at?: string | null;
  valid_until?: string | null;
  created_at: string;
  updated_at: string;
  score?: number;
};

export type MemoryResponse = {
  memories: Memory[];
  counts_by_layer: Record<string, number>;
  query?: string;
};

export type Action = {
  id: string;
  kind: string;
  state: string;
  risk: string;
  autonomy: string;
  workflow_id?: string | null;
  payload: Record<string, unknown>;
  attempts: number;
  max_attempts: number;
  policy_reasons: string[];
  result: Record<string, unknown>;
  verification: Record<string, unknown>;
  error?: string | null;
  proposed_at: string;
  executed_at?: string | null;
  verified_at?: string | null;
};

export type Approval = {
  id: string;
  summary: string;
  rationale: string[];
  risk: string;
  decision?: string | null;
  note?: string | null;
  requested_at: string;
  decided_at?: string | null;
  action?: Action | null;
};

export type Integration = {
  id: string;
  provider: string;
  label: string;
  account?: string | null;
  status: string;
  mode: string;
  scopes: string[];
  capabilities: string[];
  last_sync_at?: string | null;
  health_note?: string | null;
};

export type Workflow = {
  id: string;
  kind: string;
  status: string;
  current_step?: string | null;
  steps: { name: string; status: string; note?: string | null; attempts?: number }[];
  context: Record<string, any>;
  llm_calls: number;
  checkpoint_at?: string | null;
  error?: string | null;
  created_at: string;
  updated_at: string;
};

export type Scenario = {
  id: string;
  label: string;
  description: string;
  sender: string;
  subject: string;
};

export type SimulationResult = {
  duplicate: boolean;
  event: {
    id: string;
    source: string;
    actor?: string | null;
    processing_status: string;
    content_trust: string;
    guard_notes: string[];
  };
  result: {
    event_id: string;
    intent: string;
    confidence: number;
    summary: string;
    workflow_id?: string | null;
    workflow_status?: string | null;
    created: string[];
    blocked: boolean;
  } | null;
};

export type User = {
  id: string;
  name: string;
  email: string;
  timezone: string;
  working_hours: { start: string; end: string };
  policies: Record<string, any>;
  kill_switch: boolean;
};

export const api = {
  overview: () => request<Overview>("/overview"),
  conversations: () => request<{ conversations: Conversation[] }>("/conversations"),
  calendar: () => request<CalendarData>("/calendar"),
  tasks: () => request<{ tasks: Task[] }>("/tasks"),
  setTaskStatus: (id: string, status: string) =>
    request<Task>(`/tasks/${id}`, { method: "PATCH", body: JSON.stringify({ status }) }),
  commitments: () => request<{ commitments: Commitment[] }>("/commitments"),
  setCommitmentStatus: (id: string, status: string) =>
    request<Commitment>(`/commitments/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  memory: (params: { layer?: string; q?: string } = {}) => {
    const search = new URLSearchParams();
    if (params.layer) search.set("layer", params.layer);
    if (params.q) search.set("q", params.q);
    const suffix = search.toString();
    return request<MemoryResponse>(`/memory${suffix ? `?${suffix}` : ""}`);
  },
  correctMemory: (id: string, content: string) =>
    request<Memory>(`/memory/${id}/correct`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  confirmMemory: (id: string) =>
    request<Memory>(`/memory/${id}/confirm`, { method: "POST" }),
  deleteMemory: (id: string) => request<{ deleted: string }>(`/memory/${id}`, { method: "DELETE" }),
  activity: () => request<{ activity: AuditEntry[] }>("/activity"),
  actions: () => request<{ actions: Action[] }>("/actions"),
  workflows: () => request<{ workflows: Workflow[] }>("/workflows"),
  runWorkflow: (id: string) => request<Workflow>(`/workflows/${id}/run`, { method: "POST" }),
  approvals: () => request<{ pending: Approval[]; recent: Approval[] }>("/approvals"),
  decide: (id: string, approved: boolean, note?: string) =>
    request<{ approval: Approval; action: Action; workflow: Workflow | null }>(
      `/approvals/${id}/decide`,
      { method: "POST", body: JSON.stringify({ approved, note }) },
    ),
  integrations: () => request<{ integrations: Integration[] }>("/integrations"),
  reconnect: (provider: string) =>
    request<Integration>(`/integrations/${provider}/reconnect`, { method: "POST" }),
  policies: () => request<{ user: User; kill_switch: boolean }>("/policies"),
  updatePolicies: (policies: Record<string, unknown>) =>
    request<User>("/policies", { method: "PUT", body: JSON.stringify({ policies }) }),
  killSwitch: (active: boolean, reason?: string) =>
    request<{ active: boolean; cancelled_actions: number; cancelled_workflows: number }>(
      "/control/kill-switch",
      { method: "POST", body: JSON.stringify({ active, reason }) },
    ),
  scenarios: () => request<{ scenarios: Scenario[] }>("/simulate/scenarios"),
  simulate: (payload: { scenario?: string; body?: string; subject?: string; sender?: string }) =>
    request<SimulationResult>("/simulate", { method: "POST", body: JSON.stringify(payload) }),
};
