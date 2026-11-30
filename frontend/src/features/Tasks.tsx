import { useMemo, useState } from "react";
import {
  ArrowRightLeft,
  Check,
  CircleSlash,
  Clock,
  HandshakeIcon,
  Link2,
  Loader2,
  Send,
} from "lucide-react";
import { api, type Commitment, type Task } from "../services/api";
import { useApi } from "../lib/useApi";
import { cx, formatDay, titleCase } from "../lib/format";
import { Badge, Empty, ErrorState, Loading, Panel, SectionHeader } from "../components/ui";

const STATUS_ORDER = ["todo", "in_progress", "blocked", "done", "cancelled"];

export function Tasks({ pulse }: { pulse: number }) {
  const tasksApi = useApi(api.tasks, [pulse]);
  const commitmentsApi = useApi(api.commitments, [pulse]);
  const [busy, setBusy] = useState<string | null>(null);

  const owedByYou = useMemo(
    () => (commitmentsApi.data?.commitments ?? []).filter((item) => item.direction === "user_owes"),
    [commitmentsApi.data],
  );
  const owedToYou = useMemo(
    () => (commitmentsApi.data?.commitments ?? []).filter((item) => item.direction === "owed_to_user"),
    [commitmentsApi.data],
  );

  const tasks = useMemo(() => {
    const list = tasksApi.data?.tasks ?? [];
    return [...list].sort(
      (a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status),
    );
  }, [tasksApi.data]);

  if (tasksApi.loading && !tasksApi.data) return <Loading label="Gathering your work" />;
  if (tasksApi.error) return <ErrorState message={tasksApi.error} onRetry={() => void tasksApi.reload()} />;

  async function setStatus(task: Task, status: string) {
    setBusy(task.id);
    try {
      await api.setTaskStatus(task.id, status);
      await tasksApi.reload(true);
    } finally {
      setBusy(null);
    }
  }

  async function setCommitment(commitment: Commitment, status: string) {
    setBusy(commitment.id);
    try {
      await api.setCommitmentStatus(commitment.id, status);
      await commitmentsApi.reload(true);
    } finally {
      setBusy(null);
    }
  }

  async function followUp(commitment: Commitment) {
    setBusy(commitment.id);
    try {
      await api.followUpCommitment(commitment.id);
      await commitmentsApi.reload(true);
    } finally {
      setBusy(null);
    }
  }

  const openCount = tasks.filter((task) => !["done", "cancelled"].includes(task.status)).length;
  const blockedCount = tasks.filter((task) => task.status === "blocked").length;

  return (
    <div className="space-y-6">
      <div className="grid gap-6 lg:grid-cols-2">
        <CommitmentColumn
          title="You owe"
          subtitle="Promises you made. NightOwl checks whether they happened."
          items={owedByYou}
          busy={busy}
          onStatus={setCommitment}
          tone="owl"
        />
        <CommitmentColumn
          title="Owed to you"
          subtitle="Promises made to you. Silence is a signal, not a status."
          items={owedToYou}
          busy={busy}
          onStatus={setCommitment}
          onFollowUp={followUp}
          tone="sky"
        />
      </div>

      <Panel className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] px-5 py-4">
          <SectionHeader
            title="Tasks"
            subtitle="Detected from conversations, commitments and workflows — not typed by you."
          />
          <div className="flex items-center gap-2">
            <Badge tone="info">{openCount} open</Badge>
            {blockedCount > 0 && <Badge tone="critical">{blockedCount} blocked</Badge>}
          </div>
        </div>

        <ul className="divide-y divide-white/[0.05]">
          {tasks.length === 0 && (
            <li className="p-6">
              <Empty title="No tasks" hint="Simulate a message that assigns you work." />
            </li>
          )}
          {tasks.map((task) => {
            const done = task.status === "done";
            return (
              <li key={task.id} className="flex items-start gap-3.5 px-5 py-3.5">
                <button
                  onClick={() => void setStatus(task, done ? "todo" : "done")}
                  disabled={busy === task.id}
                  aria-label={done ? "Reopen task" : "Complete task"}
                  className={cx(
                    "mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md border transition-colors",
                    done
                      ? "border-sage-400/40 bg-sage-400/20 text-sage-400"
                      : "border-white/15 text-transparent hover:border-owl-400/50",
                  )}
                >
                  {busy === task.id ? (
                    <Loader2 className="h-3 w-3 animate-spin text-mist-400" />
                  ) : (
                    <Check className="h-3 w-3" />
                  )}
                </button>

                <div className="min-w-0 flex-1">
                  <p
                    className={cx(
                      "text-[13px] font-medium leading-snug",
                      done ? "text-mist-500 line-through" : "text-mist-100",
                    )}
                  >
                    {task.title}
                  </p>
                  {task.description && (
                    <p className="mt-0.5 line-clamp-2 text-[11.5px] leading-relaxed text-mist-500">
                      {task.description}
                    </p>
                  )}
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                    {task.project && <Badge tone="normal">{task.project.name}</Badge>}
                    {task.due_at && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-mist-500">
                        <Clock className="h-3 w-3" />
                        {formatDay(task.due_at)}
                      </span>
                    )}
                    {task.risk === "overdue" && <Badge tone="critical">overdue</Badge>}
                    {task.risk === "high" && <Badge tone="high">at risk</Badge>}
                    {task.blocked_by_titles && task.blocked_by_titles.length > 0 && (
                      <span className="inline-flex items-center gap-1 text-[11px] text-rose-400/90">
                        <Link2 className="h-3 w-3" />
                        blocked by {task.blocked_by_titles[0]}
                      </span>
                    )}
                    <Badge tone="info">from {task.source_kind}</Badge>
                  </div>
                </div>

                <button
                  onClick={() => void setStatus(task, task.status === "blocked" ? "in_progress" : "blocked")}
                  disabled={busy === task.id || done}
                  className="btn-ghost !px-2 !py-1 text-[11px]"
                  title={task.status === "blocked" ? "Mark unblocked" : "Mark blocked"}
                >
                  <CircleSlash className="h-3 w-3" />
                </button>
              </li>
            );
          })}
        </ul>
      </Panel>
    </div>
  );
}

function CommitmentColumn({
  title,
  subtitle,
  items,
  busy,
  onStatus,
  onFollowUp,
  tone,
}: {
  title: string;
  subtitle: string;
  items: Commitment[];
  busy: string | null;
  onStatus: (commitment: Commitment, status: string) => Promise<void>;
  onFollowUp?: (commitment: Commitment) => Promise<void>;
  tone: "owl" | "sky";
}) {
  return (
    <Panel className="panel-pad">
      <SectionHeader
        title={title}
        subtitle={subtitle}
        action={
          <Badge tone={tone === "owl" ? "high" : "normal"}>
            {items.filter((item) => item.status !== "fulfilled").length} open
          </Badge>
        }
      />
      <div className="mt-4 space-y-2.5">
        {items.length === 0 && <Empty title="Nothing recorded" />}
        {items.map((commitment) => (
          <div key={commitment.id} className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
            <div className="flex items-start justify-between gap-3">
              <p className="text-[12.5px] leading-snug text-mist-100">{commitment.description}</p>
              <Badge
                tone={
                  commitment.status === "overdue" || commitment.status === "broken"
                    ? "critical"
                    : commitment.status === "fulfilled"
                      ? "low"
                      : "info"
                }
              >
                {titleCase(commitment.status)}
              </Badge>
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-mist-500">
              {commitment.counterparty && (
                <span className="inline-flex items-center gap-1">
                  <ArrowRightLeft className="h-3 w-3" />
                  {commitment.counterparty.name}
                </span>
              )}
              {commitment.deadline && <span>{formatDay(commitment.deadline)}</span>}
              <span className="font-mono text-[10px] text-mist-600">
                {Math.round(commitment.confidence * 100)}% conf
              </span>
            </div>
            {commitment.status !== "fulfilled" && commitment.status !== "dismissed" && (
              <div className="mt-2.5 flex gap-2">
                <button
                  onClick={() => void onStatus(commitment, "fulfilled")}
                  disabled={busy === commitment.id}
                  className="btn-ghost !px-2.5 !py-1.5 text-[11px]"
                >
                  <Check className="h-3 w-3" />
                  Fulfilled
                </button>
                {commitment.direction === "owed_to_user" && (
                  <button
                    onClick={() => void (onFollowUp ? onFollowUp(commitment) : onStatus(commitment, "pending"))}
                    disabled={busy === commitment.id}
                    className="btn-ghost !px-2.5 !py-1.5 text-[11px]"
                  >
                    <Send className="h-3 w-3" />
                    Follow up
                  </button>
                )}
                <button
                  onClick={() => void onStatus(commitment, "dismissed")}
                  disabled={busy === commitment.id}
                  className="btn-ghost !px-2.5 !py-1.5 text-[11px] text-mist-400"
                >
                  <HandshakeIcon className="h-3 w-3" />
                  Dismiss
                </button>
              </div>
            )}
          </div>
        ))}
      </div>
    </Panel>
  );
}
