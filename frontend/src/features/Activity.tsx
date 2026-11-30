import { useState } from "react";
import {
  AlertOctagon,
  BadgeCheck,
  Check,
  ChevronRight,
  CircleSlash,
  Loader2,
  Play,
  Plug,
  RotateCcw,
  ShieldOff,
  ShieldCheck,
  Timer,
  X,
} from "lucide-react";
import {
  api,
  type Action,
  type Approval,
  type AuditEntry,
  type Integration,
  type User,
  type Workflow,
} from "../services/api";
import { useApi } from "../lib/useApi";
import { CATEGORY_META, cx, formatFull, relativeTime, titleCase } from "../lib/format";
import {
  Badge,
  Empty,
  ErrorState,
  Loading,
  Panel,
  ReasonList,
  SectionHeader,
  StateChip,
  Toggle,
  WarningNote,
  reasonLabel,
} from "../components/ui";

type Bundle = {
  approvals: { pending: Approval[]; recent: Approval[] };
  policies: { user: User; kill_switch: boolean };
  integrations: { integrations: Integration[] };
  actions: { actions: Action[] };
  workflows: { workflows: Workflow[] };
  activity: { activity: AuditEntry[] };
};

const POLICY_TOGGLES: {
  key: string;
  label: string;
  hint: string;
  risky?: boolean;
}[] = [
  {
    key: "autonomous_scheduling",
    label: "Autonomous scheduling",
    hint: "Create calendar events within policy without asking. Ambiguous times still require approval.",
  },
  {
    key: "autonomous_routine_acknowledgements",
    label: "Routine acknowledgements",
    hint: "Send clear scheduling confirmations automatically. Everything else still needs you.",
  },
  {
    key: "respect_quiet_hours",
    label: "Respect working hours",
    hint: "Never message anyone outside your working hours on your behalf.",
  },
  {
    key: "allow_private_document_sharing",
    label: "Allow private attachments",
    hint: "Off by default. Lets NightOwl share files marked private.",
    risky: true,
  },
];

export function Activity({ pulse }: { pulse: number }) {
  const { data, loading, error, reload } = useApi<Bundle>(async () => {
    const [approvals, policies, integrations, actions, workflows, activity] = await Promise.all([
      api.approvals(),
      api.policies(),
      api.integrations(),
      api.actions(),
      api.workflows(),
      api.activity(),
    ]);
    return { approvals, policies, integrations, actions, workflows, activity };
  }, [pulse]);

  const [busy, setBusy] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [drafts, setDrafts] = useState<Record<string, Record<string, string>>>({});
  const [filter, setFilter] = useState<string>("");
  const [googleNotice, setGoogleNotice] = useState<string | null>(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("google") === "connected") {
      return "Google account connected (Gmail & Google Calendar live).";
    }
    if (params.get("slack") === "connected") {
      return "Slack workspace connected live.";
    }
    const err = params.get("google_error") || params.get("slack_error");
    return err ? `OAuth error: ${err}` : null;
  });

  if (loading && !data) return <Loading label="Loading control plane" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;
  if (!data) return null;

  const killSwitch = data.policies.kill_switch;
  const user = data.policies.user;
  const pending = data.approvals.pending;

  async function decide(approval: Approval, approved: boolean) {
    setBusy(approval.id);
    try {
      const edited = approved ? drafts[approval.id] : undefined;
      await api.decide(approval.id, approved, notes[approval.id] || undefined, edited);
      setNotes((prev) => {
        const next = { ...prev };
        delete next[approval.id];
        return next;
      });
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[approval.id];
        return next;
      });
      await reload(true);
    } finally {
      setBusy(null);
    }
  }

  function updateDraftField(approval: Approval, field: string, value: string) {
    setDrafts((prev) => ({
      ...prev,
      [approval.id]: {
        ...(prev[approval.id] ?? {}),
        [field]: value,
      },
    }));
  }

  async function toggleKillSwitch(active: boolean) {
    setBusy("kill-switch");
    try {
      await api.killSwitch(active, active ? "operator engaged kill switch" : "operator released");
      await reload(true);
    } finally {
      setBusy(null);
    }
  }

  async function togglePolicy(key: string, value: boolean) {
    setBusy(key);
    try {
      await api.updatePolicies({ [key]: value });
      await reload(true);
    } finally {
      setBusy(null);
    }
  }

  async function reconnect(provider: string) {
    setBusy(provider);
    try {
      const updated = await api.reconnect(provider);
      setGoogleNotice(`${updated.label} connected (${updated.account}).`);
      await reload(true);
    } catch (err) {
      setGoogleNotice(err instanceof Error ? err.message : `Reconnect failed for ${provider}`);
    } finally {
      setBusy(null);
    }
  }

  async function syncSlack() {
    setBusy("slack-sync");
    try {
      const res = await api.slackSync();
      setGoogleNotice(
        res.warning
          ? res.warning
          : `Synced Slack (${res.team}: ${res.channels_checked} channels, ${res.fetched} messages checked, ${res.new_events} new events, ${res.processed} processed).`,
      );
      await reload(true);
    } catch (err) {
      setGoogleNotice(err instanceof Error ? err.message : "Slack sync failed");
    } finally {
      setBusy(null);
    }
  }

  async function syncGithub() {
    setBusy("github-sync");
    try {
      const res = await api.githubSync();
      setGoogleNotice(
        `Synced GitHub (${res.account ?? "live"}: ${res.fetched} items checked, ${res.new_events} new events, ${res.processed} processed).`,
      );
      await reload(true);
    } catch (err) {
      setGoogleNotice(err instanceof Error ? err.message : "GitHub sync failed");
    } finally {
      setBusy(null);
    }
  }

  async function connectGoogle() {
    setBusy("google-connect");
    try {
      const { auth_url } = await api.googleConnectUrl();
      window.location.href = auth_url;
    } catch (err) {
      setGoogleNotice(err instanceof Error ? err.message : "Could not start Google OAuth");
      setBusy(null);
    }
  }

  async function syncGoogle() {
    setBusy("google-sync");
    try {
      const res = await api.googleSync();
      const skippedPart = res.skipped ? `, ${res.skipped} filtered` : "";
      setGoogleNotice(
        `Synced Google inbox (${res.fetched} checked${skippedPart}, ${res.new_events} new events, ${res.processed} processed).`,
      );
      await reload(true);
    } catch (err) {
      setGoogleNotice(err instanceof Error ? err.message : "Google sync failed");
    } finally {
      setBusy(null);
    }
  }

  async function disconnectGoogle() {
    setBusy("google-disconnect");
    try {
      await api.googleDisconnect();
      setGoogleNotice("Google account disconnected.");
      await reload(true);
    } finally {
      setBusy(null);
    }
  }

  const googleRows = data.integrations.integrations.filter((i) =>
    ["gmail", "google_calendar"].includes(i.provider),
  );
  const googleLive = googleRows.some((i) => i.mode === "live");
  const googleConnected = googleRows.every((i) => i.status === "connected");
  const slackConn = data.integrations.integrations.find((i) => i.provider === "slack");
  const githubConn = data.integrations.integrations.find((i) => i.provider === "github");

  async function resume(workflow: Workflow) {
    setBusy(workflow.id);
    try {
      await api.runWorkflow(workflow.id);
      await reload(true);
    } finally {
      setBusy(null);
    }
  }

  const categories = Array.from(
    new Set(data.activity.activity.map((entry) => entry.category)),
  );
  const visibleActivity = filter
    ? data.activity.activity.filter((entry) => entry.category === filter)
    : data.activity.activity;

  return (
    <div className="space-y-6">
      <div className="grid gap-6 xl:grid-cols-[1.5fr_1fr]">
        <Panel className="panel-pad">
          <SectionHeader
            title="Waiting for you"
            subtitle="Nothing consequential leaves the system without a decision recorded here."
            action={<Badge tone={pending.length ? "high" : "low"}>{pending.length} pending</Badge>}
          />
          <div className="mt-4 space-y-3">
            {pending.length === 0 && (
              <Empty title="No approvals waiting" hint="You are fully caught up." />
            )}
            {pending.map((approval) => (
              <article key={approval.id} className="rounded-xl border border-owl-400/20 bg-owl-400/[0.04] p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-[13px] font-medium leading-snug text-mist-100">
                      {approval.summary}
                    </p>
                    <p className="mt-1 text-[11px] text-mist-500">
                      requested {relativeTime(approval.requested_at)}
                      {approval.action && ` · ${titleCase(approval.action.kind)} · ${approval.action.risk} risk`}
                    </p>
                  </div>
                  <Badge tone={approval.risk}>{approval.risk}</Badge>
                </div>

                <ReasonList reasons={approval.rationale} />

                {approval.action && (() => {
                  const payload = approval.action.payload ?? {};
                  const titleKey =
                    typeof payload.subject === "string"
                      ? "subject"
                      : typeof payload.title === "string"
                        ? "title"
                        : null;
                  const bodyKey =
                    typeof payload.body === "string"
                      ? "body"
                      : typeof payload.description === "string"
                        ? "description"
                        : typeof payload.text === "string"
                          ? "text"
                          : null;
                  if (!titleKey && !bodyKey) return null;

                  const draft = drafts[approval.id] ?? {};
                  const currentTitle = titleKey ? (draft[titleKey] ?? String(payload[titleKey] ?? "")) : "";
                  const currentBody = bodyKey ? (draft[bodyKey] ?? String(payload[bodyKey] ?? "")) : "";
                  const hasEdits =
                    (titleKey && draft[titleKey] !== undefined && draft[titleKey] !== String(payload[titleKey] ?? "")) ||
                    (bodyKey && draft[bodyKey] !== undefined && draft[bodyKey] !== String(payload[bodyKey] ?? ""));

                  return (
                    <div className="mt-3 space-y-2 rounded-lg border border-white/[0.08] bg-ink-950/60 p-3">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[10px] uppercase tracking-wider text-mist-400">
                          Editable draft
                        </span>
                        {hasEdits && (
                          <div className="flex items-center gap-2">
                            <Badge tone="high">edited</Badge>
                            <button
                              type="button"
                              onClick={() =>
                                setDrafts((prev) => {
                                  const next = { ...prev };
                                  delete next[approval.id];
                                  return next;
                                })
                              }
                              className="text-[10.5px] text-mist-400 underline hover:text-mist-200"
                            >
                              Reset
                            </button>
                          </div>
                        )}
                      </div>
                      {Array.isArray(payload.to) && payload.to.length > 0 && (
                        <p className="text-[11px] text-mist-500">
                          To: <span className="text-mist-300">{payload.to.join(", ")}</span>
                        </p>
                      )}
                      {titleKey && (
                        <input
                          value={currentTitle}
                          onChange={(e) => updateDraftField(approval, titleKey, e.target.value)}
                          placeholder={titleKey === "subject" ? "Email subject" : "Title"}
                          aria-label={titleKey}
                          className="w-full rounded-lg border border-white/10 bg-ink-950 px-2.5 py-1.5 text-[12px] font-medium text-mist-100 placeholder:text-mist-600 focus:border-owl-400/50 focus:outline-none"
                        />
                      )}
                      {bodyKey && (
                        <textarea
                          value={currentBody}
                          onChange={(e) => updateDraftField(approval, bodyKey, e.target.value)}
                          rows={4}
                          aria-label={bodyKey}
                          className="w-full resize-y rounded-lg border border-white/10 bg-ink-950 px-2.5 py-2 font-sans text-[12px] leading-relaxed text-mist-200 placeholder:text-mist-600 focus:border-owl-400/50 focus:outline-none"
                        />
                      )}
                    </div>
                  );
                })()}

                <input
                  value={notes[approval.id] ?? ""}
                  onChange={(event) =>
                    setNotes((prev) => ({ ...prev, [approval.id]: event.target.value }))
                  }
                  placeholder="Optional note for the audit trail…"
                  className="mt-3 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[12px] text-mist-200 placeholder:text-mist-600"
                />

                <div className="mt-3 flex gap-2">
                  <button
                    onClick={() => void decide(approval, true)}
                    disabled={busy === approval.id || killSwitch}
                    className="btn-primary !px-3 !py-1.5 text-[12px]"
                  >
                    {busy === approval.id ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Check className="h-3.5 w-3.5" />
                    )}
                    Approve & execute
                  </button>
                  <button
                    onClick={() => void decide(approval, false)}
                    disabled={busy === approval.id}
                    className="btn-ghost !px-3 !py-1.5 text-[12px]"
                  >
                    <X className="h-3.5 w-3.5" />
                    Reject
                  </button>
                </div>
                {killSwitch && (
                  <p className="mt-2 text-[11px] text-rose-400">
                    Kill switch is engaged — release it before approving.
                  </p>
                )}
              </article>
            ))}
          </div>
        </Panel>

        <div className="space-y-6">
          <Panel className={cx("panel-pad", killSwitch && "border-rose-400/30 bg-rose-400/[0.03]")}>
            <SectionHeader
              title="Kill switch"
              subtitle="Stops new actions, cancels queued ones and parks running workflows. Only you can release it."
            />
            <div className="mt-4 flex items-center justify-between gap-4 rounded-xl border border-white/[0.07] bg-ink-950/50 px-4 py-3">
              <div className="flex items-center gap-3">
                {killSwitch ? (
                  <ShieldOff className="h-5 w-5 text-rose-400" />
                ) : (
                  <ShieldCheck className="h-5 w-5 text-sage-400" />
                )}
                <div>
                  <p className="text-[12.5px] font-medium text-mist-100">
                    {killSwitch ? "Execution stopped" : "Execution permitted"}
                  </p>
                  <p className="text-[11px] text-mist-500">
                    {killSwitch ? "No external effects will run." : "Within your policies."}
                  </p>
                </div>
              </div>
              <Toggle
                checked={killSwitch}
                onChange={(value) => void toggleKillSwitch(value)}
                disabled={busy === "kill-switch"}
                label="Toggle kill switch"
              />
            </div>
            {killSwitch && (
              <div className="mt-3">
                <WarningNote>
                  Queued actions were cancelled and workflows parked. Restarting requires an explicit
                  approval of each pending action.
                </WarningNote>
              </div>
            )}
          </Panel>

          <Panel className="panel-pad">
            <SectionHeader title="Autonomy policies" subtitle="Enforced by the backend, not by a prompt." />
            <div className="mt-4 space-y-3">
              {POLICY_TOGGLES.map((toggle) => {
                const value = Boolean(user.policies?.[toggle.key]);
                return (
                  <div key={toggle.key} className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="text-[12.5px] font-medium text-mist-200">{toggle.label}</p>
                      <p className="mt-0.5 text-[11px] leading-relaxed text-mist-500">{toggle.hint}</p>
                      {toggle.risky && value && (
                        <p className="mt-1 text-[10.5px] text-rose-400">
                          This widens what the agent can do. Use deliberately.
                        </p>
                      )}
                    </div>
                    <Toggle
                      checked={value}
                      onChange={(next) => void togglePolicy(toggle.key, next)}
                      disabled={busy === toggle.key}
                      label={toggle.label}
                    />
                  </div>
                );
              })}
            </div>
          </Panel>
        </div>
      </div>

      <div className="grid gap-6 xl:grid-cols-2">
        <Panel className="panel-pad">
          <SectionHeader
            title="Connected integrations"
            subtitle="Minimum scopes. Health is monitored, degradation is visible."
            action={
              <div className="flex flex-wrap items-center gap-2">
                {googleLive && !googleConnected && (
                  <button
                    onClick={() => void connectGoogle()}
                    disabled={busy === "google-connect"}
                    className="btn-primary !px-2.5 !py-1.5 text-[11px]"
                  >
                    {busy === "google-connect" ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Plug className="h-3 w-3" />
                    )}
                    Connect Google
                  </button>
                )}
                {googleLive && googleConnected && (
                  <>
                    <button
                      onClick={() => void syncGoogle()}
                      disabled={busy === "google-sync"}
                      className="btn-ghost !px-2.5 !py-1.5 text-[11px]"
                    >
                      {busy === "google-sync" ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <RotateCcw className="h-3 w-3" />
                      )}
                      Sync Inbox
                    </button>
                    <button
                      onClick={() => void disconnectGoogle()}
                      disabled={busy === "google-disconnect"}
                      className="btn-ghost !px-2.5 !py-1.5 text-[11px] text-mist-400"
                    >
                      Disconnect
                    </button>
                  </>
                )}
                {slackConn?.mode === "live" && slackConn.status === "connected" && (
                  <button
                    onClick={() => void syncSlack()}
                    disabled={busy === "slack-sync"}
                    className="btn-ghost !px-2.5 !py-1.5 text-[11px]"
                  >
                    {busy === "slack-sync" ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RotateCcw className="h-3 w-3" />
                    )}
                    Sync Slack
                  </button>
                )}
                {githubConn?.mode === "live" && githubConn.status === "connected" && (
                  <button
                    onClick={() => void syncGithub()}
                    disabled={busy === "github-sync"}
                    className="btn-ghost !px-2.5 !py-1.5 text-[11px]"
                  >
                    {busy === "github-sync" ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <RotateCcw className="h-3 w-3" />
                    )}
                    Sync GitHub
                  </button>
                )}
              </div>
            }
          />
          {googleNotice && (
            <div className="mt-3 rounded-lg border border-sky-400/20 bg-sky-400/10 px-3 py-2 text-[11.5px] text-sky-200">
              {googleNotice}
            </div>
          )}
          <div className="mt-4 space-y-2.5">
            {data.integrations.integrations.map((integration) => (
              <div
                key={integration.id}
                className="rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3"
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-white/5 text-mist-400">
                      <Plug className="h-3.5 w-3.5" />
                    </span>
                    <div>
                      <p className="text-[12.5px] font-medium text-mist-100">{integration.label}</p>
                      <p className="text-[10.5px] text-mist-500">
                        {integration.mode} · {integration.account}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge
                      tone={
                        integration.status === "connected"
                          ? "low"
                          : integration.status === "degraded"
                            ? "high"
                            : "critical"
                      }
                      dot
                    >
                      {integration.status}
                    </Badge>
                    {integration.status !== "connected" && (
                      <button
                        onClick={() => void reconnect(integration.provider)}
                        disabled={busy === integration.provider}
                        className="btn-ghost !px-2 !py-1 text-[11px]"
                      >
                        <RotateCcw className="h-3 w-3" />
                        Retry
                      </button>
                    )}
                  </div>
                </div>
                {integration.health_note && (
                  <p className="mt-2 text-[11px] leading-relaxed text-owl-300/80">{integration.health_note}</p>
                )}
                <div className="mt-2 flex flex-wrap gap-1">
                  {integration.capabilities.map((capability) => (
                    <span
                      key={capability}
                      className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[9.5px] text-mist-400"
                    >
                      {capability}
                    </span>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </Panel>

        <Panel className="panel-pad">
          <SectionHeader
            title="Workflows"
            subtitle="Durable state, checkpointed after every step."
            action={<Badge tone="info">{data.workflows.workflows.length}</Badge>}
          />
          <div className="mt-4 space-y-3">
            {data.workflows.workflows.length === 0 && <Empty title="No workflows yet" />}
            {data.workflows.workflows.slice(0, 6).map((workflow) => (
              <div key={workflow.id} className="rounded-xl border border-white/[0.06] px-3.5 py-3">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-[12.5px] font-medium text-mist-100">{titleCase(workflow.kind)}</p>
                  <div className="flex items-center gap-2">
                    <StateChip state={workflow.status} />
                    {(workflow.status === "waiting" || workflow.status === "awaiting_approval") && (
                      <button
                        onClick={() => void resume(workflow)}
                        disabled={busy === workflow.id || killSwitch}
                        className="btn-ghost !px-2 !py-1 text-[11px]"
                      >
                        <Play className="h-3 w-3" />
                        Resume
                      </button>
                    )}
                  </div>
                </div>
                <div className="mt-2 flex gap-1">
                  {workflow.steps.map((step) => (
                    <span
                      key={step.name}
                      title={`${step.name} · ${step.status}`}
                      className={cx(
                        "h-1.5 flex-1 rounded-full",
                        step.status === "done"
                          ? "bg-sage-400/70"
                          : step.status === "failed"
                            ? "bg-rose-400/70"
                            : step.status === "running"
                              ? "bg-owl-400/70"
                              : "bg-white/10",
                      )}
                    />
                  ))}
                </div>
                {workflow.error && (
                  <p className="mt-2 text-[11px] text-rose-400">{workflow.error}</p>
                )}
                {workflow.context?.chosen_slot?.starts_at && (
                  <p className="mt-1.5 flex items-center gap-1 text-[11px] text-mist-500">
                    <Timer className="h-3 w-3" />
                    chosen {formatFull(workflow.context.chosen_slot.starts_at)}
                  </p>
                )}
              </div>
            ))}
          </div>
        </Panel>
      </div>

      <Panel className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] px-5 py-4">
          <SectionHeader
            title="Action ledger"
            subtitle="Every effect, its policy reasons, and the verification that confirmed it."
          />
          <Badge tone="info">{data.actions.actions.length} actions</Badge>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left">
            <thead>
              <tr className="border-b border-white/[0.06] text-[10px] uppercase tracking-wider text-mist-500">
                <th className="px-5 py-2 font-medium">Action</th>
                <th className="px-3 py-2 font-medium">State</th>
                <th className="px-3 py-2 font-medium">Risk</th>
                <th className="px-3 py-2 font-medium">Autonomy</th>
                <th className="px-3 py-2 font-medium">Attempts</th>
                <th className="px-3 py-2 font-medium">Verification</th>
              </tr>
            </thead>
            <tbody>
              {data.actions.actions.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-5 py-6 text-[12px] text-mist-500">
                    No actions yet.
                  </td>
                </tr>
              )}
              {data.actions.actions.slice(0, 12).map((action) => {
                const verified = Boolean(action.verification?.verified);
                return (
                  <tr key={action.id} className="border-b border-white/[0.04] last:border-0">
                    <td className="px-5 py-2.5">
                      <p className="text-[12px] text-mist-200">{titleCase(action.kind)}</p>
                      <p className="font-mono text-[10px] text-mist-600">
                        {action.id.slice(0, 8)} · {relativeTime(action.proposed_at)}
                      </p>
                    </td>
                    <td className="px-3 py-2.5"><StateChip state={action.state} /></td>
                    <td className="px-3 py-2.5">
                      <Badge tone={action.risk}>{action.risk}</Badge>
                    </td>
                    <td className="px-3 py-2.5 text-[11.5px] text-mist-400">{action.autonomy}</td>
                    <td className="px-3 py-2.5 num text-[11.5px] text-mist-400">
                      {action.attempts}/{action.max_attempts}
                    </td>
                    <td className="px-3 py-2.5">
                      {verified ? (
                        <span className="inline-flex items-center gap-1 text-[11px] text-sage-400">
                          <BadgeCheck className="h-3.5 w-3.5" />
                          {String(action.verification.method ?? "verified")}
                        </span>
                      ) : action.error ? (
                        <span className="text-[11px] text-rose-400">{action.error.slice(0, 44)}</span>
                      ) : (
                        <span className="text-[11px] text-mist-600">—</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel className="panel-pad">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <SectionHeader
            title="Audit trail"
            subtitle="Append-only. Every observation, decision, refusal and correction."
          />
          <div className="flex flex-wrap gap-1.5">
            <button
              onClick={() => setFilter("")}
              className={cx(
                "rounded-lg border px-2 py-1 text-[10.5px] transition-colors",
                filter === ""
                  ? "border-owl-400/40 bg-owl-400/10 text-owl-300"
                  : "border-white/[0.07] text-mist-400 hover:text-mist-200",
              )}
            >
              All
            </button>
            {categories.map((category) => (
              <button
                key={category}
                onClick={() => setFilter(category)}
                className={cx(
                  "rounded-lg border px-2 py-1 text-[10.5px] transition-colors",
                  filter === category
                    ? "border-owl-400/40 bg-owl-400/10 text-owl-300"
                    : "border-white/[0.07] text-mist-400 hover:text-mist-200",
                )}
              >
                {CATEGORY_META[category]?.label ?? titleCase(category)}
              </button>
            ))}
          </div>
        </div>

        <ol className="mt-4 max-h-[520px] space-y-0 overflow-y-auto pr-1">
          {visibleActivity.map((entry, index) => {
            const meta = CATEGORY_META[entry.category] ?? { label: titleCase(entry.category), tone: "text-mist-400" };
            return (
              <li key={entry.id} className="relative flex gap-3 pb-3">
                {index < visibleActivity.length - 1 && (
                  <span className="absolute left-[7px] top-4 h-full w-px bg-white/[0.07]" aria-hidden="true" />
                )}
                <span
                  className={cx(
                    "relative z-10 mt-1.5 h-[15px] w-[15px] shrink-0 rounded-full border-2 border-ink-900 bg-current",
                    meta.tone,
                  )}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline justify-between gap-3">
                    <p className="text-[12px] leading-snug text-mist-200">{entry.summary}</p>
                    <span className="shrink-0 font-mono text-[10px] text-mist-600">
                      {relativeTime(entry.at)}
                    </span>
                  </div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-2">
                    <span className={cx("text-[10px] uppercase tracking-wider", meta.tone)}>{meta.label}</span>
                    {entry.severity !== "info" && (
                      <span
                        className={cx(
                          "text-[10px] uppercase tracking-wider",
                          entry.severity === "critical" || entry.severity === "error"
                            ? "text-rose-400"
                            : "text-owl-300",
                        )}
                      >
                        {entry.severity}
                      </span>
                    )}
                    <span className="font-mono text-[10px] text-mist-600">{entry.actor}</span>
                  </div>
                  {Object.keys(entry.detail ?? {}).length > 0 && (
                    <details className="group mt-1">
                      <summary className="flex cursor-pointer items-center gap-1 text-[10.5px] text-mist-500 hover:text-mist-300">
                        <ChevronRight className="h-3 w-3 transition-transform group-open:rotate-90" />
                        detail
                      </summary>
                      <pre className="mt-1 max-h-56 overflow-auto rounded-lg border border-white/[0.06] bg-ink-950/70 p-2.5 font-mono text-[10.5px] leading-relaxed text-mist-400">
                        {JSON.stringify(entry.detail, null, 2)}
                      </pre>
                    </details>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      </Panel>

      <p className="flex items-center justify-center gap-2 pb-2 text-[11px] text-mist-600">
        <AlertOctagon className="h-3 w-3" />
        Policy reason codes are shown in plain language. Raw codes remain in the audit detail.
        <CircleSlash className="h-3 w-3" />
        {reasonLabel("policy.kill_switch_active")}
      </p>
    </div>
  );
}
