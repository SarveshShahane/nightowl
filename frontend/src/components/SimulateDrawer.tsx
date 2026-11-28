import { useEffect, useState } from "react";
import { ArrowRight, Check, Loader2, ShieldAlert, X } from "lucide-react";
import { api, type Scenario, type SimulationResult } from "../services/api";
import { cx, titleCase } from "../lib/format";
import { Badge } from "./ui";

export function SimulateDrawer({
  onClose,
  onDone,
}: {
  onClose: () => void;
  onDone: () => void;
}) {
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [running, setRunning] = useState<string | null>(null);
  const [result, setResult] = useState<SimulationResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [sender, setSender] = useState("priya@northwind.dev");

  useEffect(() => {
    api.scenarios().then((response) => setScenarios(response.scenarios)).catch(() => {
      setError("Could not load scenarios. Is the backend running?");
    });
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function run(payload: { scenario?: string; subject?: string; body?: string; sender?: string }, key: string) {
    setRunning(key);
    setError(null);
    setResult(null);
    try {
      const response = await api.simulate(payload);
      setResult(response);
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Simulation failed");
    } finally {
      setRunning(null);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-ink-950/70 backdrop-blur-sm" onClick={onClose} />
      <div className="relative flex h-full w-full max-w-[520px] flex-col border-l border-white/10 bg-ink-900 shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.06] px-6 py-5">
          <div>
            <h2 className="text-[15px] font-semibold text-mist-100">Simulate an inbound event</h2>
            <p className="mt-1 text-[12px] leading-relaxed text-mist-500">
              Runs the same ingestion, guard, understanding, policy and execution path as a real
              webhook.
            </p>
          </div>
          <button onClick={onClose} className="btn-ghost !p-2" aria-label="Close">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
          <div className="space-y-2">
            {scenarios.map((scenario) => (
              <button
                key={scenario.id}
                disabled={running !== null}
                onClick={() => run({ scenario: scenario.id }, scenario.id)}
                className={cx(
                  "group flex w-full items-start gap-3 rounded-xl border border-white/[0.07] bg-white/[0.02] px-4 py-3 text-left transition-colors hover:border-owl-400/30 hover:bg-owl-400/[0.04]",
                  running === scenario.id && "border-owl-400/40 bg-owl-400/[0.06]",
                )}
              >
                <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-white/5 text-mist-400 group-hover:text-owl-300">
                  {running === scenario.id ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <ArrowRight className="h-3.5 w-3.5" />
                  )}
                </span>
                <span className="min-w-0">
                  <span className="block text-[13px] font-medium text-mist-100">{scenario.label}</span>
                  <span className="mt-0.5 block text-[11px] leading-relaxed text-mist-500">
                    {scenario.description}
                  </span>
                </span>
              </button>
            ))}
          </div>

          <div className="rounded-xl border border-white/[0.07] p-4">
            <p className="label">Write your own</p>
            <input
              value={sender}
              onChange={(event) => setSender(event.target.value)}
              placeholder="sender@example.com"
              className="mt-3 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[13px] text-mist-200 placeholder:text-mist-600"
            />
            <input
              value={subject}
              onChange={(event) => setSubject(event.target.value)}
              placeholder="Subject"
              className="mt-2 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[13px] text-mist-200 placeholder:text-mist-600"
            />
            <textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              rows={4}
              placeholder="Can we meet Thursday afternoon to review the API integration?"
              className="mt-2 w-full resize-none rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-[13px] leading-relaxed text-mist-200 placeholder:text-mist-600"
            />
            <button
              className="btn-primary mt-3 w-full"
              disabled={!body.trim() || running !== null}
              onClick={() => run({ body, subject, sender }, "custom")}
            >
              {running === "custom" ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowRight className="h-4 w-4" />}
              Send through NightOwl
            </button>
          </div>

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-rose-400/25 bg-rose-400/[0.06] px-3 py-2 text-[12px] text-rose-400">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
              {error}
            </div>
          )}

          {result && <ResultCard result={result} />}
        </div>
      </div>
    </div>
  );
}

function ResultCard({ result }: { result: SimulationResult }) {
  const outcome = result.result;
  const blocked = outcome?.blocked || result.event.processing_status === "quarantined";

  return (
    <div
      className={cx(
        "rounded-xl border p-4",
        blocked
          ? "border-rose-400/25 bg-rose-400/[0.05]"
          : "border-sage-400/25 bg-sage-400/[0.04]",
      )}
    >
      <div className="flex items-center gap-2">
        {blocked ? (
          <ShieldAlert className="h-4 w-4 text-rose-400" />
        ) : (
          <Check className="h-4 w-4 text-sage-400" />
        )}
        <p className="text-[13px] font-medium text-mist-100">
          {blocked ? "No action taken" : "Processed"}
        </p>
        {outcome && <Badge tone="info">{titleCase(outcome.intent)}</Badge>}
      </div>
      {outcome && (
        <p className="mt-2 text-[12px] leading-relaxed text-mist-300">{outcome.summary}</p>
      )}
      <div className="mt-3 flex flex-wrap gap-1.5">
        <Badge tone="info">event {result.event.processing_status}</Badge>
        <Badge tone={result.event.content_trust === "suspicious" ? "critical" : "info"}>
          {result.event.content_trust}
        </Badge>
        {outcome?.workflow_status && <Badge tone="normal">workflow {outcome.workflow_status}</Badge>}
      </div>
      {result.event.guard_notes.length > 0 && (
        <ul className="mt-3 space-y-1 text-[11px] text-mist-400">
          {result.event.guard_notes.map((note) => (
            <li key={note}>· {note}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
