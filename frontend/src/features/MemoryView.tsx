import { useEffect, useState } from "react";
import {
  Brain,
  Check,
  Eraser,
  Loader2,
  Pencil,
  Search,
  ShieldQuestion,
  TriangleAlert,
} from "lucide-react";
import { api, type Memory } from "../services/api";
import { useApi } from "../lib/useApi";
import { cx, formatDay, relativeTime, titleCase } from "../lib/format";
import { Badge, Confidence, Empty, ErrorState, Loading, Panel, SectionHeader } from "../components/ui";

const LAYERS = [
  { id: "", label: "All" },
  { id: "episodic", label: "Episodic" },
  { id: "semantic", label: "Semantic" },
  { id: "procedural", label: "Procedural" },
  { id: "prospective", label: "Prospective" },
];

const STATUS_TONE: Record<string, string> = {
  confirmed: "low",
  inferred: "normal",
  unresolved: "high",
  conflicted: "critical",
  corrected: "info",
};

export function MemoryView({ pulse }: { pulse: number }) {
  const [layer, setLayer] = useState("");
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  const { data, loading, error, reload } = useApi(
    () => api.memory({ layer: layer || undefined, q: submitted || undefined }),
    [layer, submitted, pulse],
  );

  useEffect(() => {
    setEditing(null);
  }, [layer, submitted]);

  if (loading && !data) return <Loading label="Reading memory" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;

  async function act(id: string, action: () => Promise<unknown>) {
    setBusy(id);
    try {
      await action();
      await reload(true);
    } finally {
      setBusy(null);
      setEditing(null);
    }
  }

  const memories = data?.memories ?? [];
  const counts = data?.counts_by_layer ?? {};
  const total = Object.values(counts).reduce((sum, value) => sum + value, 0);

  return (
    <div className="space-y-6">
      <Panel className="panel-pad">
        <SectionHeader
          title="What NightOwl knows"
          subtitle="Four layers, every item source-attributed. Nothing here is an assumption without a label."
          action={<Badge tone="info">{total} memories</Badge>}
        />

        <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap gap-1.5">
            {LAYERS.map((item) => {
              const count = item.id ? counts[item.id] ?? 0 : total;
              return (
                <button
                  key={item.id || "all"}
                  onClick={() => setLayer(item.id)}
                  className={cx(
                    "rounded-lg border px-2.5 py-1.5 text-[11.5px] transition-colors",
                    layer === item.id
                      ? "border-owl-400/40 bg-owl-400/10 text-owl-300"
                      : "border-white/[0.07] text-mist-400 hover:border-white/20 hover:text-mist-200",
                  )}
                >
                  {item.label}
                  <span className="ml-1.5 font-mono text-[10px] text-mist-500">{count}</span>
                </button>
              );
            })}
          </div>

          <form
            className="flex items-center gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              setSubmitted(query.trim());
            }}
          >
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-mist-500" />
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Recall by meaning…"
                className="w-full rounded-lg border border-white/10 bg-ink-950 py-2 pl-8 pr-3 text-[12px] text-mist-200 placeholder:text-mist-600 sm:w-56"
              />
            </div>
            <button type="submit" className="btn-ghost !px-3 !py-2 text-[12px]">
              Recall
            </button>
            {submitted && (
              <button
                type="button"
                onClick={() => {
                  setQuery("");
                  setSubmitted("");
                }}
                className="text-[11px] text-mist-500 hover:text-mist-300"
              >
                clear
              </button>
            )}
          </form>
        </div>
      </Panel>

      <div className="grid gap-3 lg:grid-cols-2">
        {memories.length === 0 && (
          <div className="lg:col-span-2">
            <Empty title="Nothing matches" hint="Try a different layer or query." />
          </div>
        )}
        {memories.map((memory) => (
          <MemoryCard
            key={memory.id}
            memory={memory}
            busy={busy === memory.id}
            editing={editing === memory.id}
            draft={draft}
            onStartEdit={() => {
              setEditing(memory.id);
              setDraft(memory.content);
            }}
            onCancel={() => setEditing(null)}
            onDraft={setDraft}
            onConfirm={() => void act(memory.id, () => api.confirmMemory(memory.id))}
            onDelete={() => void act(memory.id, () => api.deleteMemory(memory.id))}
            onSave={() => void act(memory.id, () => api.correctMemory(memory.id, draft))}
          />
        ))}
      </div>
    </div>
  );
}

function MemoryCard({
  memory,
  busy,
  editing,
  draft,
  onStartEdit,
  onCancel,
  onDraft,
  onConfirm,
  onDelete,
  onSave,
}: {
  memory: Memory;
  busy: boolean;
  editing: boolean;
  draft: string;
  onStartEdit: () => void;
  onCancel: () => void;
  onDraft: (value: string) => void;
  onConfirm: () => void;
  onDelete: () => void;
  onSave: () => void;
}) {
  const conflicted = memory.status === "conflicted";
  return (
    <Panel
      className={cx(
        "flex flex-col p-4",
        conflicted && "border-rose-400/25 bg-rose-400/[0.03]",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="label">{titleCase(memory.layer)} · {titleCase(memory.kind)}</p>
          <h3 className="mt-1 text-[13.5px] font-medium leading-snug text-mist-100">{memory.subject}</h3>
        </div>
        <Badge tone={STATUS_TONE[memory.status] ?? "info"}>{titleCase(memory.status)}</Badge>
      </div>

      {conflicted ? (
        <div className="mt-2 flex items-start gap-2 rounded-lg border border-rose-400/20 bg-rose-400/[0.06] px-2.5 py-2 text-[11.5px] leading-relaxed text-mist-300">
          <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
          Two sources disagree. Both statements are kept — confirm the correct one.
        </div>
      ) : null}

      {editing ? (
        <div className="mt-2">
          <textarea
            value={draft}
            onChange={(event) => onDraft(event.target.value)}
            rows={4}
            className="w-full resize-none rounded-lg border border-owl-400/30 bg-ink-950 px-3 py-2 text-[12.5px] leading-relaxed text-mist-100"
          />
          <div className="mt-2 flex gap-2">
            <button onClick={onSave} disabled={busy || !draft.trim()} className="btn-primary !px-3 !py-1.5 text-[11.5px]">
              {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Check className="h-3 w-3" />}
              Save correction
            </button>
            <button onClick={onCancel} className="btn-ghost !px-3 !py-1.5 text-[11.5px]">
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <p className="mt-2 text-[12.5px] leading-relaxed text-mist-300">{memory.content}</p>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2 text-[10.5px] text-mist-500">
        <Confidence value={memory.confidence} />
        <span className="flex items-center gap-1 rounded bg-white/5 px-1.5 py-0.5 font-mono text-[9.5px]">
          <Brain className="h-2.5 w-2.5" />
          {memory.source.kind}
          {memory.source.id ? `:${memory.source.id.slice(0, 6)}` : ""}
        </span>
        <span>seen {relativeTime(memory.last_verified_at ?? memory.updated_at)}</span>
        {memory.valid_until && <span>valid until {formatDay(memory.valid_until)}</span>}
      </div>

      {memory.related?.project || memory.related?.person ? (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {memory.related.project && <Badge tone="normal">{memory.related.project.name}</Badge>}
          {memory.related.person && <Badge tone="info">{memory.related.person.name}</Badge>}
          {memory.tags.map((tag) => (
            <span key={tag} className="rounded bg-white/5 px-1.5 py-0.5 text-[10px] text-mist-500">
              #{tag}
            </span>
          ))}
        </div>
      ) : null}

      <div className="mt-3 flex flex-wrap gap-2 border-t border-white/[0.06] pt-3">
        {memory.status !== "confirmed" && (
          <button onClick={onConfirm} disabled={busy} className="btn-ghost !px-2.5 !py-1 text-[11px]">
            <Check className="h-3 w-3" />
            Confirm
          </button>
        )}
        <button onClick={onStartEdit} disabled={busy} className="btn-ghost !px-2.5 !py-1 text-[11px]">
          <Pencil className="h-3 w-3" />
          Correct
        </button>
        {conflicted && (
          <button disabled className="btn-ghost !px-2.5 !py-1 text-[11px] text-mist-500" title="Resolve by correcting one statement">
            <ShieldQuestion className="h-3 w-3" />
            Resolve
          </button>
        )}
        <button
          onClick={onDelete}
          disabled={busy}
          className="btn-ghost !ml-auto !px-2.5 !py-1 text-[11px] text-mist-400 hover:text-rose-400"
        >
          <Eraser className="h-3 w-3" />
          Forget
        </button>
      </div>
    </Panel>
  );
}
