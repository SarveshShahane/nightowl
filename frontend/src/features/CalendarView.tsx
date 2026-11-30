import { useState } from "react";
import {
  CalendarPlus,
  ChevronDown,
  Clock,
  Coffee,
  FileText,
  Loader2,
  ShieldCheck,
  Sparkles,
  Target,
} from "lucide-react";
import { api, type Meeting, type TranscriptIngestResponse } from "../services/api";
import { useApi } from "../lib/useApi";
import { cx, dayKey, formatDay, formatTime, titleCase } from "../lib/format";
import { Badge, Empty, ErrorState, Loading, Panel, SectionHeader } from "../components/ui";

export function CalendarView({ pulse }: { pulse: number }) {
  const { data, loading, error, reload } = useApi(api.calendar, [pulse]);
  const [adhocOpen, setAdhocOpen] = useState(false);
  const [adhocTitle, setAdhocTitle] = useState("");
  const [adhocNotes, setAdhocNotes] = useState("");
  const [adhocBusy, setAdhocBusy] = useState(false);
  const [adhocOutcome, setAdhocOutcome] = useState<TranscriptIngestResponse | null>(null);
  const [adhocError, setAdhocError] = useState<string | null>(null);

  if (loading && !data) return <Loading label="Reading your calendar" />;
  if (error) return <ErrorState message={error} onRetry={() => void reload()} />;
  if (!data) return null;

  async function submitAdhoc() {
    if (!adhocNotes.trim()) return;
    setAdhocBusy(true);
    setAdhocError(null);
    setAdhocOutcome(null);
    try {
      const res = await api.ingestMeetingTranscript(null, {
        title: adhocTitle.trim() || "Meeting notes",
        transcript: adhocNotes,
      });
      setAdhocOutcome(res);
      setAdhocNotes("");
      setAdhocTitle("");
      await reload(true);
    } catch (err) {
      setAdhocError(err instanceof Error ? err.message : "Failed to process transcript");
    } finally {
      setAdhocBusy(false);
    }
  }

  const grouped = data.meetings.reduce<Record<string, Meeting[]>>((acc, meeting) => {
    const key = dayKey(meeting.starts_at);
    acc[key] = acc[key] ? [...acc[key], meeting] : [meeting];
    return acc;
  }, {});

  return (
    <div className="grid gap-6 xl:grid-cols-[1.6fr_1fr]">
      <div className="space-y-6">
        <Panel className="panel-pad">
          <SectionHeader
            title="Schedule"
            subtitle={`Working hours ${data.working_hours.start}–${data.working_hours.end} · ${data.timezone}`}
            action={
              <div className="flex items-center gap-2">
                <button
                  onClick={() => setAdhocOpen((v) => !v)}
                  className="btn-ghost !px-2.5 !py-1 text-[11px]"
                >
                  <FileText className="h-3 w-3" />
                  Log notes
                </button>
                <Badge tone="info">{data.meetings.length} meetings</Badge>
              </div>
            }
          />
          {adhocOpen && (
            <div className="mt-4 space-y-2 rounded-xl border border-white/[0.08] bg-ink-950/60 p-3.5">
              <p className="label">Post-meeting notes or transcript</p>
              <input
                value={adhocTitle}
                onChange={(e) => setAdhocTitle(e.target.value)}
                placeholder="Meeting title (e.g. API Sync)"
                className="w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-1.5 text-[12px] text-mist-100 placeholder:text-mist-600"
              />
              <textarea
                value={adhocNotes}
                onChange={(e) => setAdhocNotes(e.target.value)}
                rows={4}
                placeholder="Paste notes or speaker transcript… e.g.&#10;Priya: I'll send the API schema by Wednesday.&#10;Decision: Launch OAuth on Dec 10."
                className="w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[12px] text-mist-200 placeholder:text-mist-600"
              />
              <button
                onClick={() => void submitAdhoc()}
                disabled={adhocBusy || !adhocNotes.trim()}
                className="btn-primary !px-3 !py-1.5 text-[11.5px]"
              >
                {adhocBusy ? <Loader2 className="h-3 w-3 animate-spin" /> : <FileText className="h-3 w-3" />}
                Extract decisions &amp; tasks
              </button>
              {adhocError && <p className="text-[11.5px] text-rose-400">{adhocError}</p>}
              {adhocOutcome && <p className="text-[11.5px] text-sage-400">{adhocOutcome.summary}</p>}
            </div>
          )}
          <div className="mt-5 space-y-5">
            {Object.keys(grouped).length === 0 && <Empty title="Nothing on the calendar" />}
            {Object.entries(grouped).map(([key, meetings]) => (
              <div key={key}>
                <p className="label mb-2">{key === "unscheduled" ? "Unscheduled" : formatDay(meetings[0].starts_at)}</p>
                <div className="space-y-2">
                  {meetings.map((meeting) => (
                    <MeetingRow key={meeting.id} meeting={meeting} onReload={() => void reload(true)} />
                  ))}
                </div>
              </div>
            ))}
          </div>
        </Panel>

        {data.busy_blocks.filter((block) => block.kind === "focus").length > 0 && (
          <Panel className="panel-pad">
            <SectionHeader
              title="Protected time"
              subtitle="Focus blocks are a preference the scheduler respects, not a hard wall."
            />
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
              {data.busy_blocks
                .filter((block) => block.kind === "focus")
                .slice(0, 4)
                .map((block) => (
                  <div
                    key={`${block.starts_at}-${block.label}`}
                    className="flex items-center gap-3 rounded-xl border border-sage-400/15 bg-sage-400/[0.04] px-3 py-2.5"
                  >
                    <Coffee className="h-4 w-4 text-sage-400" />
                    <div>
                      <p className="text-[12px] font-medium text-mist-200">{block.label}</p>
                      <p className="text-[11px] text-mist-500">
                        {formatDay(block.starts_at)} · {formatTime(block.starts_at)} – {formatTime(block.ends_at)}
                      </p>
                    </div>
                  </div>
                ))}
            </div>
          </Panel>
        )}
      </div>

      <div className="space-y-6">
        <Panel className="panel-pad">
          <SectionHeader
            title="Next suitable slots"
            subtitle="Scored, not guessed: working hours, buffers, focus time and attendee time zones."
          />
          <div className="mt-4 space-y-2.5">
            {data.suggested_slots.length === 0 && <Empty title="No free slot found" />}
            {data.suggested_slots.map((slot, index) => (
              <div
                key={slot.starts_at}
                className={cx(
                  "rounded-xl border px-3.5 py-3",
                  index === 0
                    ? "border-owl-400/25 bg-owl-400/[0.05]"
                    : "border-white/[0.06] bg-white/[0.02]",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    {index === 0 ? (
                      <Target className="h-3.5 w-3.5 text-owl-300" />
                    ) : (
                      <CalendarPlus className="h-3.5 w-3.5 text-mist-500" />
                    )}
                    <p className="text-[12.5px] font-medium text-mist-100">
                      {formatDay(slot.starts_at)} · {formatTime(slot.starts_at)}
                    </p>
                  </div>
                  <span className="num text-[11px] text-mist-500">{slot.score.toFixed(0)}</span>
                </div>
                {slot.reasons.length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {slot.reasons.slice(0, 3).map((reason) => (
                      <span
                        key={reason}
                        className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[9.5px] text-mist-400"
                      >
                        {reason.replaceAll("_", " ")}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </Panel>

        <Panel className="panel-pad">
          <SectionHeader title="How slots are chosen" />
          <ul className="mt-3 space-y-2 text-[11.5px] leading-relaxed text-mist-400">
            <li className="flex gap-2"><Clock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mist-500" />Working hours and a 10-minute buffer around existing meetings.</li>
            <li className="flex gap-2"><Coffee className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mist-500" />Focus blocks down-rank a slot; they never silently veto it.</li>
            <li className="flex gap-2"><Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mist-500" />Attendee time zones must be inside their working day.</li>
            <li className="flex gap-2"><ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-mist-500" />A time that had to bend the request always needs your approval.</li>
          </ul>
        </Panel>
      </div>
    </div>
  );
}

function MeetingRow({ meeting, onReload }: { meeting: Meeting; onReload: () => void }) {
  const [open, setOpen] = useState(false);
  const [transcriptOpen, setTranscriptOpen] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [busy, setBusy] = useState(false);
  const [outcomeMsg, setOutcomeMsg] = useState<string | null>(null);
  const [outcomeErr, setOutcomeErr] = useState<string | null>(null);

  const briefing = meeting.briefing as {
    objective?: string;
    open_items?: string[];
    pending_commitments?: string[];
    context?: string[];
    prior_decisions?: string[];
    outcomes?: {
      decisions?: string[];
      commitments?: string[];
      tasks?: string[];
    };
  };
  const hasBriefing = Boolean(
    briefing && (briefing.objective || briefing.open_items?.length || briefing.outcomes),
  );

  async function submitTranscript() {
    if (!transcript.trim()) return;
    setBusy(true);
    setOutcomeErr(null);
    setOutcomeMsg(null);
    try {
      const res = await api.ingestMeetingTranscript(meeting.id, { transcript });
      setOutcomeMsg(res.summary);
      setTranscript("");
      setTranscriptOpen(false);
      onReload();
    } catch (err) {
      setOutcomeErr(err instanceof Error ? err.message : "Could not process transcript");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="overflow-hidden rounded-xl border border-white/[0.06] bg-white/[0.02]">
      <button
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-start justify-between gap-3 px-3.5 py-3 text-left"
      >
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <p className="truncate text-[13px] font-medium text-mist-100">{meeting.title}</p>
            {meeting.verification_state === "verified" && (
              <span title="Verified against provider state">
                <ShieldCheck className="h-3.5 w-3.5 text-sage-400" />
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[11.5px] text-mist-400">
            {formatTime(meeting.starts_at)} – {formatTime(meeting.ends_at)}
            {meeting.attendees.filter(Boolean).length > 0 &&
              ` · ${meeting.attendees.filter(Boolean).map((a) => a!.name).join(", ")}`}
          </p>
          {meeting.project && (
            <p className="mt-0.5 text-[10.5px] uppercase tracking-wider text-mist-600">
              {meeting.project.name}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <Badge tone={meeting.status === "scheduled" ? "low" : "info"}>{titleCase(meeting.status)}</Badge>
          <ChevronDown className={cx("h-4 w-4 text-mist-500 transition-transform", open && "rotate-180")} />
        </div>
      </button>

      {open && (
        <div className="border-t border-white/[0.06] px-3.5 py-3">
          {!hasBriefing && <p className="text-[11.5px] text-mist-500">No briefing recorded for this meeting.</p>}
          {briefing.objective && (
            <div>
              <p className="label">Objective</p>
              <p className="mt-1 text-[12px] leading-relaxed text-mist-200">{briefing.objective}</p>
            </div>
          )}
          {meeting.agenda.length > 0 && (
            <div className="mt-3">
              <p className="label">Agenda</p>
              <ul className="mt-1 space-y-1">
                {meeting.agenda.map((item) => (
                  <li key={item} className="flex gap-2 text-[12px] text-mist-300">
                    <span className="text-owl-400">·</span>
                    {item}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {briefing.open_items && briefing.open_items.length > 0 && (
            <div className="mt-3">
              <p className="label">Open items</p>
              <ul className="mt-1 space-y-1">
                {briefing.open_items.map((item) => (
                  <li key={item} className="text-[12px] text-mist-300">
                    {item}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {briefing.context && briefing.context.length > 0 && (
            <div className="mt-3 rounded-lg border border-white/[0.06] bg-ink-950/50 px-3 py-2">
              <p className="label">From memory</p>
              <ul className="mt-1 space-y-1">
                {briefing.context.map((item) => (
                  <li key={item} className="text-[11.5px] leading-relaxed text-mist-400">
                    {item}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {briefing.outcomes && (
            <div className="mt-3 space-y-1.5 rounded-lg border border-sage-400/20 bg-sage-400/[0.04] px-3 py-2.5">
              <p className="label text-sage-300">Post-meeting outcomes</p>
              {briefing.outcomes.decisions && briefing.outcomes.decisions.length > 0 && (
                <p className="text-[11.5px] text-mist-200">
                  <strong>Decisions:</strong> {briefing.outcomes.decisions.join("; ")}
                </p>
              )}
              {briefing.outcomes.commitments && briefing.outcomes.commitments.length > 0 && (
                <p className="text-[11.5px] text-mist-200">
                  <strong>Commitments:</strong> {briefing.outcomes.commitments.join("; ")}
                </p>
              )}
              {briefing.outcomes.tasks && briefing.outcomes.tasks.length > 0 && (
                <p className="text-[11.5px] text-mist-200">
                  <strong>Tasks:</strong> {briefing.outcomes.tasks.join("; ")}
                </p>
              )}
            </div>
          )}

          <div className="mt-3 border-t border-white/[0.05] pt-2.5">
            <button
              type="button"
              onClick={() => setTranscriptOpen((v) => !v)}
              className="btn-ghost !px-2.5 !py-1 text-[11px]"
            >
              <FileText className="h-3 w-3" />
              {transcriptOpen ? "Hide notes form" : "Add notes / transcript"}
            </button>
            {outcomeMsg && <p className="mt-1.5 text-[11.5px] text-sage-400">{outcomeMsg}</p>}
            {outcomeErr && <p className="mt-1.5 text-[11.5px] text-rose-400">{outcomeErr}</p>}
            {transcriptOpen && (
              <div className="mt-2 space-y-2">
                <textarea
                  value={transcript}
                  onChange={(e) => setTranscript(e.target.value)}
                  rows={3}
                  placeholder="Paste meeting notes or speaker transcript to extract decisions, commitments, and follow-up tasks…"
                  className="w-full rounded-lg border border-white/10 bg-ink-950 px-2.5 py-2 text-[12px] text-mist-200 placeholder:text-mist-600"
                />
                <button
                  type="button"
                  onClick={() => void submitTranscript()}
                  disabled={busy || !transcript.trim()}
                  className="btn-primary !px-3 !py-1.5 text-[11.5px]"
                >
                  {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <FileText className="h-3 w-3" />}
                  Process transcript
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
