import {
  ArrowUpRight,
  CalendarCheck,
  CircleDot,
  Inbox,
  ListChecks,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
} from "lucide-react";
import { api, type Overview as OverviewData } from "../services/api";
import { useApi } from "../lib/useApi";
import {
  CATEGORY_META,
  cx,
  formatDay,
  formatTime,
  relativeTime,
  titleCase,
} from "../lib/format";
import { Badge, Empty, ErrorState, Loading, Panel, SectionHeader, Stat } from "../components/ui";
import type { ViewId } from "../components/Sidebar";

export function Overview({
  pulse,
  onNavigate,
  onOpenApprovals,
}: {
  pulse: number;
  onNavigate: (view: ViewId) => void;
  onOpenApprovals: () => void;
}) {
  const { data, loading, error, reload } = useApi<OverviewData>(api.overview, [pulse]);

  if (loading && !data) return <Loading label="Assembling your day" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;
  if (!data) return null;

  return (
    <div className="space-y-6">
      <Panel className="relative overflow-hidden panel-pad">
        <div
          className="pointer-events-none absolute -right-24 -top-32 h-72 w-72 rounded-full bg-owl-400/10 blur-3xl"
          aria-hidden="true"
        />
        <div className="relative flex flex-col gap-6 lg:flex-row lg:items-end lg:justify-between">
          <div className="max-w-2xl">
            <p className="label">Your digital life</p>
            <h2 className="mt-2 text-[26px] font-semibold leading-tight tracking-tight text-mist-100">
              {data.greeting}, {data.name}.
            </h2>
            <p className="mt-2 text-[13px] leading-relaxed text-mist-400">
              Here is what happened while you were away — and the two or three things that actually
              need you.
            </p>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <Badge tone={data.controls.kill_switch ? "critical" : "low"} dot>
                {data.controls.kill_switch ? "Execution stopped" : "Autonomous execution on"}
              </Badge>
              <Badge tone="high" dot>
                {data.controls.pending_approvals} awaiting your approval
              </Badge>
              <Badge tone="info" dot>
                {data.controls.connected_integrations} integrations connected
              </Badge>
              <button
                onClick={onOpenApprovals}
                className="text-[11px] font-medium text-owl-300 underline-offset-4 hover:underline"
              >
                Review queue →
              </button>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:w-[420px]">
            <MiniStat icon={Inbox} label="Processed" value={data.stats.messages_processed} />
            <MiniStat icon={CalendarCheck} label="Meetings" value={data.stats.meetings_scheduled} />
            <MiniStat icon={ListChecks} label="Tasks" value={data.stats.tasks_identified} />
            <MiniStat
              icon={TriangleAlert}
              label="Attention"
              value={data.stats.needs_attention}
              tone="text-owl-300"
            />
          </div>
        </div>
      </Panel>

      <div className="grid gap-6 xl:grid-cols-[1.55fr_1fr]">
        <div className="space-y-6">
          <Panel className="panel-pad">
            <SectionHeader
              title="Priority attention"
              subtitle="Ranked by consequence, with the evidence behind each call."
              action={
                <Badge tone={data.attention.length ? "high" : "low"}>
                  {data.attention.length} item{data.attention.length === 1 ? "" : "s"}
                </Badge>
              }
            />
            <div className="mt-4 space-y-3">
              {data.attention.length === 0 && (
                <Empty title="Nothing requires you right now" hint="NightOwl is watching." />
              )}
              {data.attention.map((item) => (
                <article
                  key={item.id}
                  className={cx(
                    "rounded-xl border-l-2 bg-white/[0.02] px-4 py-3.5",
                    item.severity === "critical"
                      ? "border-l-rose-400 border-y border-r border-white/[0.05]"
                      : item.severity === "high"
                        ? "border-l-owl-400 border-y border-r border-white/[0.05]"
                        : "border-l-sky-400 border-y border-r border-white/[0.05]",
                  )}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <h3 className="text-[13.5px] font-medium leading-snug text-mist-100">
                        {item.title}
                      </h3>
                      <p className="mt-1 text-[12px] leading-relaxed text-mist-400">{item.detail}</p>
                    </div>
                    <Badge tone={item.severity}>{titleCase(item.kind)}</Badge>
                  </div>

                  {item.evidence.length > 0 && (
                    <ul className="mt-2.5 space-y-0.5">
                      {item.evidence.map((line) => (
                        <li key={line} className="flex gap-1.5 text-[11px] leading-relaxed text-mist-500">
                          <CircleDot className="mt-0.5 h-2.5 w-2.5 shrink-0 text-mist-600" />
                          {line}
                        </li>
                      ))}
                    </ul>
                  )}

                  {item.suggested_action && (
                    <button
                      onClick={() => onNavigate(hrefToView(item.href))}
                      className="mt-2.5 inline-flex items-center gap-1 text-[11px] font-medium text-owl-300 hover:text-owl-400"
                    >
                      {item.suggested_action}
                      <ArrowUpRight className="h-3 w-3" />
                    </button>
                  )}
                </article>
              ))}
            </div>
          </Panel>

          <Panel className="panel-pad">
            <SectionHeader
              title="Recent autonomous activity"
              subtitle="Every step is explained and reversible by policy."
              action={<Badge tone="info">audited</Badge>}
            />
            <ol className="mt-4 space-y-0">
              {data.recent_activity.slice(0, 7).map((entry, index) => {
                const meta = CATEGORY_META[entry.category] ?? { label: titleCase(entry.category), tone: "text-mist-400" };
                return (
                  <li key={entry.id} className="relative flex gap-3 pb-3.5">
                    {index < Math.min(6, data.recent_activity.length - 1) && (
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
                        <p className="text-[12.5px] leading-snug text-mist-200">{entry.summary}</p>
                        <span className="shrink-0 font-mono text-[10px] text-mist-600">
                          {relativeTime(entry.at)}
                        </span>
                      </div>
                      <p className={cx("mt-0.5 text-[10.5px] uppercase tracking-wider", meta.tone)}>
                        {meta.label}
                      </p>
                    </div>
                  </li>
                );
              })}
            </ol>
          </Panel>
        </div>

        <div className="space-y-6">
          <Panel className="panel-pad">
            <SectionHeader title="Next up" subtitle="Meetings and preparation" />
            <div className="mt-4 space-y-3">
              {data.upcoming_meetings.length === 0 && <Empty title="No meetings scheduled" />}
              {data.upcoming_meetings.map((meeting) => (
                <div key={meeting.id} className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="truncate text-[13px] font-medium text-mist-100">{meeting.title}</p>
                      <p className="mt-0.5 text-[11.5px] text-mist-400">
                        {formatDay(meeting.starts_at)} · {formatTime(meeting.starts_at)} –{" "}
                        {formatTime(meeting.ends_at)}
                      </p>
                    </div>
                    {meeting.verification_state === "verified" && (
                      <Badge tone="low">
                        <ShieldCheck className="h-3 w-3" /> verified
                      </Badge>
                    )}
                  </div>
                  {meeting.attendees.filter(Boolean).length > 0 && (
                    <p className="mt-1.5 truncate text-[11px] text-mist-500">
                      with {meeting.attendees.filter(Boolean).map((a) => a!.name).join(", ")}
                    </p>
                  )}
                  {meeting.agenda.length > 0 && (
                    <div className="mt-2 flex items-center gap-1.5 text-[11px] text-owl-300">
                      <Sparkles className="h-3 w-3" />
                      Briefing ready · {meeting.agenda.length} agenda items
                    </div>
                  )}
                </div>
              ))}
            </div>
          </Panel>

          <Panel className="panel-pad">
            <SectionHeader title="Open commitments" subtitle="Promises have deadlines too." />
            <div className="mt-4 space-y-2.5">
              {data.commitments.length === 0 && <Empty title="No open commitments" />}
              {data.commitments.map((commitment) => (
                <div
                  key={commitment.id}
                  className="flex items-start justify-between gap-3 rounded-lg border border-white/[0.05] px-3 py-2.5"
                >
                  <div className="min-w-0">
                    <p className="text-[12.5px] leading-snug text-mist-200">{commitment.description}</p>
                    <p className="mt-0.5 text-[11px] text-mist-500">
                      {commitment.direction === "user_owes" ? "You owe" : "Owed to you"}
                      {commitment.counterparty ? ` · ${commitment.counterparty.name}` : ""}
                    </p>
                  </div>
                  <Badge
                    tone={
                      commitment.status === "overdue"
                        ? "critical"
                        : commitment.risk === "high"
                          ? "high"
                          : "info"
                    }
                  >
                    {commitment.status === "overdue"
                      ? "overdue"
                      : commitment.deadline
                        ? formatDay(commitment.deadline)
                        : "no date"}
                  </Badge>
                </div>
              ))}
            </div>
          </Panel>

          {data.workflows.length > 0 && (
            <Panel className="panel-pad">
              <SectionHeader title="Running workflows" subtitle="Durable, checkpointed execution" />
              <div className="mt-4 space-y-3">
                {data.workflows.map((workflow) => (
                  <div key={workflow.id}>
                    <div className="flex items-center justify-between text-[11.5px]">
                      <span className="text-mist-300">{titleCase(workflow.kind)}</span>
                      <Badge tone={workflow.status === "awaiting_approval" ? "high" : "normal"}>
                        {titleCase(workflow.status)}
                      </Badge>
                    </div>
                    <div className="mt-2 flex gap-1">
                      {workflow.steps.map((step) => (
                        <span
                          key={step.name}
                          title={`${titleCase(step.name)} · ${step.status}`}
                          className={cx(
                            "h-1 flex-1 rounded-full",
                            step.status === "done"
                              ? "bg-sage-400/80"
                              : step.status === "failed"
                                ? "bg-rose-400/80"
                                : step.status === "running"
                                  ? "bg-owl-400/80"
                                  : "bg-white/10",
                          )}
                        />
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </Panel>
          )}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Stat label="Events processed" value={data.stats.messages_processed} hint="Across all connected sources" />
        <Stat label="Active commitments" value={data.stats.pending_commitments} hint="Promises with a date attached" />
        <Stat
          label="Needs attention"
          value={data.stats.needs_attention}
          hint="Ranked, with evidence"
          accent="text-owl-300"
        />
      </div>
    </div>
  );
}

function MiniStat({
  icon: Icon,
  label,
  value,
  tone = "text-mist-100",
}: {
  icon: typeof Inbox;
  label: string;
  value: number;
  tone?: string;
}) {
  return (
    <div className="rounded-xl border border-white/[0.06] bg-ink-950/40 px-3 py-2.5">
      <Icon className="h-3.5 w-3.5 text-mist-500" />
      <p className={cx("mt-2 num text-xl font-semibold", tone)}>{value}</p>
      <p className="text-[10.5px] uppercase tracking-wider text-mist-500">{label}</p>
    </div>
  );
}

function hrefToView(href?: string | null): ViewId {
  if (!href) return "overview";
  const map: Record<string, ViewId> = {
    "/tasks": "tasks",
    "/memory": "memory",
    "/calendar": "calendar",
    "/communications": "communications",
    "/activity": "activity",
  };
  return map[href] ?? "overview";
}
