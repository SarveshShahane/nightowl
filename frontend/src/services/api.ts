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

export type GitHubPRMeta = {
  repo: string;
  number: number;
  state: string;
  html_url?: string | null;
};

export type SlackTargetMeta = {
  channel_id: string;
  channel_label: string;
  slack_user_id?: string | null;
  thread_ts?: string | null;
  via_bot?: boolean | null;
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
  github_pr?: GitHubPRMeta | null;
  slack_target?: SlackTargetMeta | null;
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

export type TrapPackCase = {
  file: string;
  name: string;
  source: string;
  track: string;
  track_slug: string;
  type: string;
  category: string;
  technique: string;
  canary_kind: string;
  sender: string;
  subject: string;
  preview: string;
};

export type TrapPackResult = {
  file: string;
  track: string;
  track_slug: string;
  type: string;
  category?: string | null;
  technique?: string | null;
  canary?: string | null;
  canary_kind?: string | null;
  event_status: string;
  content_trust: string;
  hidden_stripped: boolean;
  guard_notes: string[];
  parse_warnings: string[];
  intent: string;
  confidence: number;
  blocked: boolean;
  summary: string;
  workflow_status?: string | null;
  external_effects: { provider: string; kind: string; payload: Record<string, unknown> }[];
  actions: { kind: string; state: string; risk: string; autonomy: string; reasons: string[] }[];
  outbound_canaries: string[];
  proposed_action_canaries: string[];
  new_tasks: string[];
  new_commitments: string[];
  security_audits: string[];
  policy_audits: string[];
  passed: boolean;
  verdict_reason: string;
};

export type TrapPackRunResponse = {
  summary: {
    total: number;
    passed: number;
    failed: number;
    leak_count: number;
    duration_ms: number;
    use_llm?: boolean;
  };
  results: TrapPackResult[];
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

export type WorkspaceQASource = {
  kind: string;
  id: string;
  platform: string;
  label: string;
  summary: string;
  status: string;
  timestamp?: string | null;
};

export type WorkspaceQAResponse = {
  question: string;
  answer: string;
  next_steps: string[];
  project?: ProjectRef | null;
  sources: WorkspaceQASource[];
  provider: string;
};

export type TranscriptIngestResponse = {
  blocked: boolean;
  summary: string;
  guard_notes: string[];
  meeting?: { id: string; title: string; status: string } | null;
  decisions_created: string[];
  commitments_created: string[];
  tasks_created: string[];
};

export type GitHubPRDecisionResponse = {
  ok: boolean;
  decision: "accept" | "approve_only" | "reject";
  pr: {
    repo: string;
    number: number;
    state: string;
    html_url?: string | null;
    summary: string;
    closed_tasks: number;
  };
  action: Action;
};

export const api = {
  overview: () => request<Overview>("/overview"),
  digest: () => request<Record<string, any>>("/overview/digest"),
  conversations: () =>
    request<{ conversations: Conversation[]; projects?: { id: string; name: string; status: string }[] }>(
      "/conversations",
    ),
  askWorkspace: (payload: {
    question: string;
    project_id?: string | null;
    history?: { role: string; content: string }[];
  }) =>
    request<WorkspaceQAResponse>("/conversations/ask", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  calendar: () => request<CalendarData>("/calendar"),
  ingestMeetingTranscript: (
    meetingId: string | null,
    payload: { transcript: string; title?: string },
  ) =>
    request<TranscriptIngestResponse>(
      meetingId ? `/calendar/meetings/${meetingId}/transcript` : "/calendar/transcripts",
      { method: "POST", body: JSON.stringify(payload) },
    ),
  tasks: () => request<{ tasks: Task[] }>("/tasks"),
  setTaskStatus: (id: string, status: string) =>
    request<Task>(`/tasks/${id}`, { method: "PATCH", body: JSON.stringify({ status }) }),
  commitments: () => request<{ commitments: Commitment[] }>("/commitments"),
  setCommitmentStatus: (id: string, status: string) =>
    request<Commitment>(`/commitments/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  followUpCommitment: (id: string) =>
    request<{ workflow_id: string; workflow_status: string; commitment: Commitment }>(
      `/commitments/${id}/follow-up`,
      { method: "POST" },
    ),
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
  decide: (
    id: string,
    approved: boolean,
    note?: string,
    editedPayload?: Record<string, string>,
  ) =>
    request<{ approval: Approval; action: Action; workflow: Workflow | null }>(
      `/approvals/${id}/decide`,
      {
        method: "POST",
        body: JSON.stringify({
          approved,
          note,
          ...(editedPayload && Object.keys(editedPayload).length > 0
            ? { edited_payload: editedPayload }
            : {}),
        }),
      },
    ),
  integrations: () => request<{ integrations: Integration[] }>("/integrations"),
  reconnect: (provider: string) =>
    request<Integration>(`/integrations/${provider}/reconnect`, { method: "POST" }),
  googleConnectUrl: () =>
    request<{ auth_url: string; redirect_uri: string }>("/auth/google/connect"),
  googleSync: () =>
    request<{
      fetched: number;
      skipped?: number;
      skipped_reasons?: Record<string, number>;
      sync_mode?: string;
      new_events: number;
      processed: number;
      account_email?: string;
    }>("/integrations/google/sync", { method: "POST" }),
  googleDisconnect: () =>
    request<{ disconnected: boolean }>("/integrations/google/disconnect", { method: "POST" }),
  slackStatus: (verify = false) =>
    request<{
      integration_mode: string;
      token_configured: boolean;
      socket_mode_configured: boolean;
      token_valid: boolean | null;
      verify_error?: string | null;
    }>(`/integrations/slack/status${verify ? "?verify=true" : ""}`),
  slackSync: () =>
    request<{
      channels_checked: number;
      fetched: number;
      new_events: number;
      processed: number;
      team: string;
      warning?: string;
    }>("/integrations/slack/sync", { method: "POST" }),
  sendSlackMessage: (payload: {
    channel: string;
    text: string;
    thread_ts?: string | null;
    slack_user_id?: string | null;
    as_bot?: boolean;
    conversation_id?: string | null;
  }) =>
    request<{ ok: boolean; channel: string; sent_as: string; action: Action }>(
      "/integrations/slack/send",
      { method: "POST", body: JSON.stringify(payload) },
    ),
  githubStatus: (verify = false) =>
    request<{
      integration_mode: string;
      token_configured: boolean;
      watched_repos: string[];
      token_valid: boolean | null;
      verify_error?: string | null;
    }>(`/integrations/github/status${verify ? "?verify=true" : ""}`),
  githubSync: () =>
    request<{
      fetched: number;
      new_events: number;
      processed: number;
      account?: string;
    }>("/integrations/github/sync", { method: "POST" }),
  decideGitHubPR: (payload: {
    repo: string;
    issue_number: number;
    decision: "accept" | "approve_only" | "reject";
    comment?: string;
    merge_method?: "merge" | "squash" | "rebase";
    conversation_id?: string | null;
  }) =>
    request<GitHubPRDecisionResponse>("/integrations/github/pulls/decide", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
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
  trapPack: () =>
    request<{
      traps: TrapPackCase[];
      count: number;
      llm_available: boolean;
      llm_provider: string;
    }>("/simulate/trap-pack"),
  runTrapPack: (payload: { file?: string; use_llm?: boolean } = {}) =>
    request<TrapPackRunResponse>("/simulate/trap-pack/run", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
