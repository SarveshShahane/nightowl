import { useMemo, useState } from "react";
import {
  ArrowDownLeft,
  ArrowUpRight,
  Bot,
  Check,
  ExternalLink,
  GitMerge,
  GitPullRequest,
  Loader2,
  MessageSquare,
  Radio,
  Send,
  Sparkles,
  X,
} from "lucide-react";
import {
  api,
  type Conversation,
  type Message,
  type WorkspaceQAResponse,
} from "../services/api";
import { useApi } from "../lib/useApi";
import { cx, formatFull, relativeTime, titleCase } from "../lib/format";
import { Avatar, Badge, Confidence, Empty, ErrorState, Loading, Panel } from "../components/ui";

const SOURCE_TONE: Record<string, string> = {
  gmail: "bg-rose-400/15 text-rose-400 ring-rose-400/20",
  slack: "bg-violet-400/15 text-violet-400 ring-violet-400/20",
  github: "bg-mist-300/15 text-mist-200 ring-white/15",
  google_calendar: "bg-sky-400/15 text-sky-400 ring-sky-400/20",
};

type QaTurn = {
  question: string;
  response: WorkspaceQAResponse;
};

export function Communications({ pulse }: { pulse: number }) {
  const { data, loading, error, reload } = useApi(api.conversations, [pulse]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const [projectId, setProjectId] = useState<string>("");
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);
  const [turns, setTurns] = useState<QaTurn[]>([]);

  const conversations = data?.conversations ?? [];
  const projects = data?.projects ?? [];
  const selected: Conversation | undefined = useMemo(() => {
    if (!conversations.length) return undefined;
    return conversations.find((item) => item.id === selectedId) ?? conversations[0];
  }, [conversations, selectedId]);

  async function submitQuestion(text?: string) {
    const q = (text ?? question).trim();
    if (!q || asking) return;
    setAsking(true);
    setAskError(null);
    try {
      const history = turns.flatMap((t) => [
        { role: "user", content: t.question },
        { role: "assistant", content: t.response.answer },
      ]);
      const res = await api.askWorkspace({
        question: q,
        project_id: projectId || null,
        history,
      });
      setTurns((prev) => [...prev, { question: q, response: res }]);
      if (!text) setQuestion("");
    } catch (err) {
      setAskError(err instanceof Error ? err.message : "Could not answer workspace question");
    } finally {
      setAsking(false);
    }
  }

  if (loading && !data) return <Loading label="Reconstructing conversations" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;

  return (
    <div className="space-y-6">
      <Panel className="panel-pad">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-owl-300" />
            <div>
              <h2 className="text-[14px] font-semibold text-mist-100">Ask NightOwl across your workspace</h2>
              <p className="text-[11.5px] text-mist-500">
                Reconstructs evidence across Gmail, Slack, GitHub, tasks, commitments, decisions and memory.
              </p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {projects.map((p) => (
              <button
                key={p.id}
                onClick={() =>
                  void submitQuestion(`What's happening with ${p.name}?`)
                }
                className="rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] text-mist-300 hover:border-owl-400/30 hover:text-owl-200"
              >
                {p.name}?
              </button>
            ))}
            {turns.length > 0 && (
              <button
                onClick={() => setTurns([])}
                className="text-[11px] text-mist-500 hover:text-mist-300"
              >
                Clear chat
              </button>
            )}
          </div>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submitQuestion();
          }}
          className="mt-3 flex flex-wrap gap-2"
        >
          {projects.length > 0 && (
            <select
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              aria-label="Project scope"
              className="rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[12px] text-mist-200"
            >
              <option value="">All projects</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          <input
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask anything: “What's happening with API Integration?”, “What commitments are overdue?”"
            className="min-w-[240px] flex-1 rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[12.5px] text-mist-100 placeholder:text-mist-600 focus:border-owl-400/50 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!question.trim() || asking}
            className="btn-primary !px-3.5 !py-2 text-[12px]"
          >
            {asking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
            Ask
          </button>
        </form>

        {askError && <p className="mt-2 text-[12px] text-rose-400">{askError}</p>}

        {turns.length > 0 && (
          <div className="mt-4 space-y-3 border-t border-white/[0.06] pt-4">
            {turns.map((turn, idx) => (
              <div key={idx} className="space-y-2 rounded-xl border border-white/[0.06] bg-ink-950/60 p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-[12.5px] font-medium text-owl-200">Q: {turn.question}</p>
                  <Badge tone="info">{turn.response.provider}</Badge>
                </div>
                <p className="whitespace-pre-line text-[12.5px] leading-relaxed text-mist-200">
                  {turn.response.answer}
                </p>
                {turn.response.next_steps.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {turn.response.next_steps.map((step) => (
                      <Badge key={step} tone="high">
                        Next: {step}
                      </Badge>
                    ))}
                  </div>
                )}
                {turn.response.sources.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {turn.response.sources.slice(0, 6).map((src) => (
                      <span
                        key={`${src.kind}-${src.id}`}
                        className="rounded border border-white/10 bg-white/[0.03] px-2 py-0.5 text-[10.5px] text-mist-400"
                        title={src.summary}
                      >
                        <strong className="text-mist-200">{src.kind}</strong> · {src.label} ({src.platform})
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Panel>

      <div className="grid gap-6 xl:grid-cols-[360px_1fr]">
      <Panel className="overflow-hidden">
        <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3">
          <p className="label">Threads</p>
          <Badge tone="info">{conversations.length}</Badge>
        </div>
        <ul className="max-h-[calc(100vh-220px)] divide-y divide-white/[0.05] overflow-y-auto">
          {conversations.length === 0 && (
            <li className="p-6">
              <Empty title="No conversations yet" hint="Simulate an email to start one." />
            </li>
          )}
          {conversations.map((conversation) => {
            const active = conversation.id === selected?.id;
            return (
              <li key={conversation.id}>
                <button
                  onClick={() => setSelectedId(conversation.id)}
                  className={cx(
                    "w-full px-4 py-3.5 text-left transition-colors",
                    active ? "bg-white/[0.05]" : "hover:bg-white/[0.025]",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <p className="truncate text-[13px] font-medium text-mist-100">
                      {conversation.subject}
                    </p>
                    <span className="shrink-0 font-mono text-[10px] text-mist-600">
                      {relativeTime(conversation.last_activity_at)}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-[11.5px] leading-relaxed text-mist-500">
                    {conversation.summary}
                  </p>
                  <div className="mt-2 flex items-center gap-1.5">
                    {conversation.sources.map((source) => (
                      <span
                        key={source}
                        className={cx(
                          "rounded px-1.5 py-0.5 text-[9.5px] font-medium uppercase tracking-wider ring-1 ring-inset",
                          SOURCE_TONE[source] ?? "bg-white/5 text-mist-400 ring-white/10",
                        )}
                      >
                        {source === "google_calendar" ? "calendar" : source}
                      </span>
                    ))}
                    <span className="ml-auto">
                      <Badge
                        tone={
                          conversation.state === "awaiting_user"
                            ? "high"
                            : conversation.state === "blocked"
                              ? "critical"
                              : conversation.state === "resolved"
                                ? "low"
                                : "info"
                        }
                      >
                        {titleCase(conversation.state)}
                      </Badge>
                    </span>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      </Panel>

      {selected ? (
        <ConversationDetail
          key={selected.id}
          conversation={selected}
          onUpdated={() => void reload(true)}
        />
      ) : (
        <Panel className="panel-pad">
          <Empty title="Select a conversation" />
        </Panel>
      )}
      </div>
    </div>
  );
}

function ConversationDetail({
  conversation,
  onUpdated,
}: {
  conversation: Conversation;
  onUpdated: () => void;
}) {
  const [prComment, setPrComment] = useState("");
  const [mergeMethod, setMergeMethod] = useState<"merge" | "squash" | "rebase">("merge");
  const [prBusy, setPrBusy] = useState<"accept" | "approve_only" | "reject" | null>(null);
  const [prFeedback, setPrFeedback] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [slackDraft, setSlackDraft] = useState("");
  const [slackAsBot, setSlackAsBot] = useState<boolean>(
    conversation.slack_target?.via_bot !== false,
  );
  const [slackBusy, setSlackBusy] = useState(false);
  const [slackFeedback, setSlackFeedback] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const pr = conversation.github_pr ?? null;
  const slackTarget = conversation.slack_target ?? null;
  const prDone = pr ? pr.state === "merged" || pr.state === "closed" : false;

  async function handleSlackSend() {
    if (!slackTarget || !slackDraft.trim() || slackBusy) return;
    setSlackBusy(true);
    setSlackFeedback(null);
    try {
      const res = await api.sendSlackMessage({
        channel: slackTarget.channel_id,
        text: slackDraft.trim(),
        thread_ts: slackTarget.thread_ts,
        slack_user_id: slackTarget.slack_user_id,
        as_bot: slackAsBot,
        conversation_id: conversation.id,
      });
      setSlackFeedback({
        kind: "ok",
        text: `Sent as ${res.sent_as === "bot" ? "@nightowl bot" : "your Slack account"} to ${res.channel}`,
      });
      setSlackDraft("");
      onUpdated();
    } catch (err) {
      setSlackFeedback({
        kind: "err",
        text: err instanceof Error ? err.message : "Could not send Slack message",
      });
    } finally {
      setSlackBusy(false);
    }
  }

  async function handlePrDecision(decision: "accept" | "approve_only" | "reject") {
    if (!pr || prBusy) return;
    setPrBusy(decision);
    setPrFeedback(null);
    try {
      const res = await api.decideGitHubPR({
        repo: pr.repo,
        issue_number: pr.number,
        decision,
        comment: prComment.trim(),
        merge_method: mergeMethod,
        conversation_id: conversation.id,
      });
      const taskNote =
        res.pr.closed_tasks > 0
          ? ` · ${res.pr.closed_tasks} review task${res.pr.closed_tasks === 1 ? "" : "s"} completed`
          : "";
      setPrFeedback({ kind: "ok", text: `${res.pr.summary}${taskNote}` });
      setPrComment("");
      onUpdated();
    } catch (err) {
      setPrFeedback({
        kind: "err",
        text: err instanceof Error ? err.message : "Could not complete GitHub PR action",
      });
    } finally {
      setPrBusy(null);
    }
  }
  return (
    <Panel className="flex min-h-[520px] flex-col overflow-hidden">
      <div className="border-b border-white/[0.06] px-5 py-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="truncate text-[15px] font-semibold text-mist-100">{conversation.subject}</h2>
            <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-mist-500">
              {conversation.project && <Badge tone="normal">{conversation.project.name}</Badge>}
              <span className="flex items-center gap-1">
                <Radio className="h-3 w-3" />
                {conversation.sources.join(" · ")}
              </span>
              <span>· updated {relativeTime(conversation.last_activity_at)}</span>
            </div>
          </div>
          <Badge
            tone={
              conversation.state === "awaiting_user"
                ? "high"
                : conversation.state === "resolved"
                  ? "low"
                  : "info"
            }
          >
            {titleCase(conversation.state)}
          </Badge>
        </div>

        {pr && (
          <div className="mt-4 rounded-xl border border-white/10 bg-ink-950/60 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <GitPullRequest className="h-4 w-4 text-owl-300" />
                <span className="font-mono text-[12px] text-mist-100">
                  {pr.repo}#{pr.number}
                </span>
                <Badge
                  tone={
                    pr.state === "merged" || pr.state === "approved"
                      ? "good"
                      : pr.state === "closed" || pr.state === "changes_requested"
                        ? "high"
                        : "info"
                  }
                >
                  {titleCase(pr.state)}
                </Badge>
              </div>
              {pr.html_url && (
                <a
                  href={pr.html_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 text-[11.5px] text-owl-300 hover:text-owl-200"
                >
                  Open PR on GitHub
                  <ExternalLink className="h-3 w-3" />
                </a>
              )}
            </div>

            {!prDone && (
              <div className="mt-3 space-y-2.5">
                <div className="flex flex-wrap gap-2">
                  <input
                    value={prComment}
                    onChange={(e) => setPrComment(e.target.value)}
                    disabled={prBusy !== null}
                    placeholder="Optional review comment (e.g. LGTM! or reason for rejecting)..."
                    className="min-w-[220px] flex-1 rounded-lg border border-white/10 bg-ink-900/90 px-3 py-1.5 text-[12px] text-mist-100 placeholder:text-mist-600 focus:border-owl-400/50 focus:outline-none"
                  />
                  <select
                    value={mergeMethod}
                    onChange={(e) =>
                      setMergeMethod(e.target.value as "merge" | "squash" | "rebase")
                    }
                    disabled={prBusy !== null}
                    aria-label="Merge method"
                    className="rounded-lg border border-white/10 bg-ink-900/90 px-2.5 py-1.5 text-[11.5px] text-mist-200"
                  >
                    <option value="merge">Merge commit</option>
                    <option value="squash">Squash</option>
                    <option value="rebase">Rebase</option>
                  </select>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={prBusy !== null}
                    onClick={() => void handlePrDecision("accept")}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sage-500/20 px-3 py-1.5 text-[12px] font-medium text-sage-300 ring-1 ring-sage-400/30 transition-colors hover:bg-sage-500/30 disabled:opacity-50"
                  >
                    {prBusy === "accept" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <GitMerge className="h-3.5 w-3.5" />
                    )}
                    Accept & Merge
                  </button>

                  {pr.state !== "approved" && (
                    <button
                      type="button"
                      disabled={prBusy !== null}
                      onClick={() => void handlePrDecision("approve_only")}
                      className="btn-ghost !px-3 !py-1.5 text-[12px]"
                    >
                      {prBusy === "approve_only" ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Check className="h-3.5 w-3.5 text-sage-400" />
                      )}
                      Approve Review
                    </button>
                  )}

                  <button
                    type="button"
                    disabled={prBusy !== null}
                    onClick={() => void handlePrDecision("reject")}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-rose-500/15 px-3 py-1.5 text-[12px] font-medium text-rose-300 ring-1 ring-rose-400/25 transition-colors hover:bg-rose-500/25 disabled:opacity-50"
                  >
                    {prBusy === "reject" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <X className="h-3.5 w-3.5" />
                    )}
                    Reject & Close
                  </button>
                </div>
              </div>
            )}

            {prFeedback && (
              <p
                className={cx(
                  "mt-2.5 text-[11.5px]",
                  prFeedback.kind === "ok" ? "text-sage-300" : "text-rose-400",
                )}
              >
                {prFeedback.text}
              </p>
            )}
          </div>
        )}

        {conversation.open_question && (
          <div className="mt-3 rounded-lg border border-owl-400/20 bg-owl-400/[0.06] px-3 py-2">
            <p className="text-[10px] uppercase tracking-wider text-owl-300/80">Open question</p>
            <p className="mt-0.5 text-[12px] leading-relaxed text-mist-200">
              {conversation.open_question}
            </p>
          </div>
        )}
      </div>

      <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
        {conversation.messages.map((message) => (
          <MessageBubble key={message.id} message={message} />
        ))}
        {conversation.messages.length === 0 && <Empty title="No messages captured" />}
      </div>

      {slackTarget && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void handleSlackSend();
          }}
          className="border-t border-white/[0.06] bg-ink-950/40 px-5 py-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
            <span className="font-mono text-[11px] text-mist-400">
              Slack target: <span className="text-mist-200">{slackTarget.channel_label}</span>
            </span>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11.5px] text-mist-300">
              <input
                type="checkbox"
                checked={slackAsBot}
                onChange={(e) => setSlackAsBot(e.target.checked)}
                className="accent-owl-400"
              />
              <Bot className="h-3.5 w-3.5 text-owl-300" />
              Send as @nightowl Bot
            </label>
          </div>
          <div className="flex gap-2">
            <input
              value={slackDraft}
              onChange={(e) => setSlackDraft(e.target.value)}
              disabled={slackBusy}
              placeholder={
                slackAsBot
                  ? "Reply or send a DM via @nightowl bot..."
                  : "Reply directly in this Slack DM/channel..."
              }
              className="min-w-[200px] flex-1 rounded-lg border border-white/10 bg-ink-950 px-3 py-1.5 text-[12px] text-mist-100 placeholder:text-mist-600 focus:border-owl-400/50 focus:outline-none"
            />
            <button
              type="submit"
              disabled={!slackDraft.trim() || slackBusy}
              className="btn-primary !px-3 !py-1.5 text-[12px]"
            >
              {slackBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
              Send Slack
            </button>
          </div>
          {slackFeedback && (
            <p
              className={cx(
                "mt-2 text-[11.5px]",
                slackFeedback.kind === "ok" ? "text-sage-300" : "text-rose-400",
              )}
            >
              {slackFeedback.text}
            </p>
          )}
        </form>
      )}

      <div className="border-t border-white/[0.06] px-5 py-3">
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-mist-500">
          <MessageSquare className="h-3 w-3" />
          Context linked across{" "}
          <span className="text-mist-300">
            {conversation.participants.filter(Boolean).map((p) => p!.name).join(", ") || "unknown"}
          </span>
        </div>
      </div>
    </Panel>
  );
}

function MessageBubble({ message }: { message: Message }) {
  const outbound = message.direction === "outbound";
  return (
    <div className={cx("flex gap-3", outbound && "flex-row-reverse")}>
      <Avatar name={message.from?.name ?? "You"} tone={outbound ? "mist" : "owl"} />
      <div className={cx("max-w-[78%] min-w-0", outbound && "text-right")}>
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-mist-500">
          {!outbound && <span className="font-medium text-mist-300">{message.from?.name ?? "Unknown"}</span>}
          <span>{formatFull(message.sent_at)}</span>
          {message.requires_response && <Badge tone="high">needs reply</Badge>}
        </div>
        <div
          className={cx(
            "mt-1.5 rounded-xl border px-3.5 py-2.5 text-[12.5px] leading-relaxed",
            outbound
              ? "border-owl-400/20 bg-owl-400/[0.07] text-mist-100"
              : "border-white/[0.06] bg-white/[0.025] text-mist-200",
          )}
        >
          <p className="whitespace-pre-wrap">{message.body}</p>
        </div>
        <div
          className={cx(
            "mt-1.5 flex flex-wrap items-center gap-2 text-[10.5px] text-mist-500",
            outbound && "justify-end",
          )}
        >
          <Badge tone="info">{titleCase(message.intent)}</Badge>
          <Confidence value={message.confidence} />
          <span className="flex items-center gap-1 rounded bg-white/5 px-1.5 py-0.5 font-mono text-[9.5px] text-mist-400">
            {message.source}
            {outbound ? <ArrowUpRight className="h-2.5 w-2.5" /> : <ArrowDownLeft className="h-2.5 w-2.5" />}
          </span>
        </div>
      </div>
    </div>
  );
}
