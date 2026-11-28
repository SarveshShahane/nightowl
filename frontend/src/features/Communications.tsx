import { useMemo, useState } from "react";
import { ArrowDownLeft, ArrowUpRight, MessageSquare, Radio } from "lucide-react";
import { api, type Conversation, type Message } from "../services/api";
import { useApi } from "../lib/useApi";
import { cx, formatFull, relativeTime, titleCase } from "../lib/format";
import { Avatar, Badge, Confidence, Empty, ErrorState, Loading, Panel } from "../components/ui";

const SOURCE_TONE: Record<string, string> = {
  gmail: "bg-rose-400/15 text-rose-400 ring-rose-400/20",
  slack: "bg-violet-400/15 text-violet-400 ring-violet-400/20",
  github: "bg-mist-300/15 text-mist-200 ring-white/15",
  google_calendar: "bg-sky-400/15 text-sky-400 ring-sky-400/20",
};

export function Communications({ pulse }: { pulse: number }) {
  const { data, loading, error, reload } = useApi(api.conversations, [pulse]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const conversations = data?.conversations ?? [];
  const selected: Conversation | undefined = useMemo(() => {
    if (!conversations.length) return undefined;
    return conversations.find((item) => item.id === selectedId) ?? conversations[0];
  }, [conversations, selectedId]);

  if (loading && !data) return <Loading label="Reconstructing conversations" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;

  return (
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
        <ConversationDetail conversation={selected} />
      ) : (
        <Panel className="panel-pad">
          <Empty title="Select a conversation" />
        </Panel>
      )}
    </div>
  );
}

function ConversationDetail({ conversation }: { conversation: Conversation }) {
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
