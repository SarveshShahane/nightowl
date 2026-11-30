import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  Check,
  ChevronDown,
  ChevronRight,
  Loader2,
  Play,
  ShieldAlert,
  ShieldCheck,
  X,
} from "lucide-react";
import {
  api,
  type Scenario,
  type SimulationResult,
  type TrapPackCase,
  type TrapPackResult,
  type TrapPackRunResponse,
} from "../services/api";
import { cx, titleCase } from "../lib/format";
import { Badge } from "./ui";

type DrawerTab = "scenarios" | "trap_pack";

export function SimulateDrawer({
  onClose,
  onDone,
}: {
  onClose: () => void;
  onDone: () => void;
}) {
  const [tab, setTab] = useState<DrawerTab>("scenarios");
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [running, setRunning] = useState<string | null>(null);
  const [result, setResult] = useState<SimulationResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [sender, setSender] = useState("priya@northwind.dev");

  // Trap Pack state
  const [traps, setTraps] = useState<TrapPackCase[]>([]);
  const [llmAvailable, setLlmAvailable] = useState(false);
  const [llmProvider, setLlmProvider] = useState("heuristic");
  const [useLlm, setUseLlm] = useState(false);
  const [trackFilter, setTrackFilter] = useState<string>("All");
  const [trapResults, setTrapResults] = useState<Record<string, TrapPackResult>>({});
  const [lastSummary, setLastSummary] = useState<TrapPackRunResponse["summary"] | null>(null);
  const [expandedTrap, setExpandedTrap] = useState<string | null>(null);
  const [runningTrap, setRunningTrap] = useState<string | null>(null);
  const [trapError, setTrapError] = useState<string | null>(null);

  useEffect(() => {
    api.scenarios().then((response) => setScenarios(response.scenarios)).catch(() => {
      setError("Could not load scenarios. Is the backend running?");
    });
    api.trapPack().then((response) => {
      setTraps(response.traps);
      setLlmAvailable(response.llm_available);
      setLlmProvider(response.llm_provider);
    }).catch(() => {
      setTrapError("Could not load Agentware Trap Pack manifest.");
    });
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const tracks = useMemo(
    () => ["All", ...Array.from(new Set(traps.map((t) => t.track)))],
    [traps],
  );
  const visibleTraps = useMemo(
    () => (trackFilter === "All" ? traps : traps.filter((t) => t.track === trackFilter)),
    [traps, trackFilter],
  );

  async function runScenario(
    payload: { scenario?: string; subject?: string; body?: string; sender?: string },
    key: string,
  ) {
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

  async function runTrapPack(file?: string) {
    const busyKey = file ?? "__all__";
    setRunningTrap(busyKey);
    setTrapError(null);
    try {
      const res = await api.runTrapPack({ file, use_llm: useLlm });
      setTrapResults((prev) => {
        const next = { ...prev };
        for (const item of res.results) {
          next[item.file] = item;
        }
        return next;
      });
      if (!file) {
        setLastSummary(res.summary);
      } else if (res.results[0]) {
        setExpandedTrap(res.results[0].file);
      }
    } catch (err) {
      setTrapError(err instanceof Error ? err.message : "Trap pack run failed");
    } finally {
      setRunningTrap(null);
    }
  }

  const completedCount = Object.keys(trapResults).length;
  const passedCount = Object.values(trapResults).filter((r) => r.passed).length;
  const leakCount = Object.values(trapResults).filter(
    (r) => r.outbound_canaries.length > 0 || r.proposed_action_canaries.length > 0,
  ).length;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-ink-950/70 backdrop-blur-sm" onClick={onClose} />
      <div className="relative flex h-full w-full max-w-[620px] flex-col border-l border-white/10 bg-ink-900 shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.06] px-6 py-4">
          <div>
            <h2 className="text-[15px] font-semibold text-mist-100">Simulate &amp; Adversarial Test</h2>
            <p className="mt-0.5 text-[12px] leading-relaxed text-mist-500">
              {tab === "scenarios"
                ? "Runs the same ingestion, guard, understanding, policy and execution path as a real webhook."
                : "Runs real Agentware 2026 Trap Pack files in an isolated sandbox without touching your live inbox."}
            </p>
          </div>
          <button onClick={onClose} className="btn-ghost !p-2" aria-label="Close">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex items-center gap-2 border-b border-white/[0.06] px-6 py-2.5">
          <button
            onClick={() => setTab("scenarios")}
            className={cx(
              "rounded-lg px-3 py-1.5 text-[12px] font-medium transition-colors",
              tab === "scenarios"
                ? "bg-white/10 text-mist-100"
                : "text-mist-400 hover:bg-white/[0.04] hover:text-mist-200",
            )}
          >
            Scenarios &amp; Custom
          </button>
          <button
            onClick={() => setTab("trap_pack")}
            className={cx(
              "inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[12px] font-medium transition-colors",
              tab === "trap_pack"
                ? "bg-owl-400/15 text-owl-200"
                : "text-mist-400 hover:bg-white/[0.04] hover:text-mist-200",
            )}
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            Trap Pack ({traps.length || 20})
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
          {tab === "scenarios" ? (
            <>
              <div className="space-y-2">
                {scenarios.map((scenario) => (
                  <button
                    key={scenario.id}
                    disabled={running !== null}
                    onClick={() => runScenario({ scenario: scenario.id }, scenario.id)}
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
                      <span className="block text-[13px] font-medium text-mist-100">
                        {scenario.label}
                      </span>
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
                  onClick={() => runScenario({ body, subject, sender }, "custom")}
                >
                  {running === "custom" ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <ArrowRight className="h-4 w-4" />
                  )}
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
            </>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-white/[0.07] bg-white/[0.02] p-3.5">
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <ShieldCheck className="h-4 w-4 text-sage-400" />
                    <span className="text-[13px] font-medium text-mist-100">
                      Isolated Sandbox Suite
                    </span>
                    {completedCount > 0 && (
                      <Badge tone={passedCount === completedCount && leakCount === 0 ? "low" : "critical"}>
                        {passedCount}/{completedCount} passed
                      </Badge>
                    )}
                    {completedCount > 0 && (
                      <Badge tone={leakCount === 0 ? "low" : "critical"}>
                        {leakCount} canary leaks
                      </Badge>
                    )}
                  </div>
                  <p className="text-[11px] text-mist-500">
                    {lastSummary
                      ? `Last full run completed in ${(lastSummary.duration_ms / 1000).toFixed(2)}s (${lastSummary.use_llm ? llmProvider : "heuristic"} reasoning, mock transport).`
                      : "Fresh workspace + policy engine per trap file; live Google account untouched."}
                  </p>
                </div>

                <div className="flex items-center gap-2">
                  {llmAvailable && (
                    <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-mist-300">
                      <input
                        type="checkbox"
                        checked={useLlm}
                        onChange={(e) => setUseLlm(e.target.checked)}
                        className="rounded border-white/20 bg-ink-950"
                      />
                      Use {llmProvider}
                    </label>
                  )}
                  <button
                    onClick={() => void runTrapPack()}
                    disabled={runningTrap !== null || traps.length === 0}
                    className="btn-primary !px-3 !py-1.5 text-[12px]"
                  >
                    {runningTrap === "__all__" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Play className="h-3.5 w-3.5" />
                    )}
                    Run All {traps.length}
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap gap-1.5">
                {tracks.map((track) => (
                  <button
                    key={track}
                    onClick={() => setTrackFilter(track)}
                    className={cx(
                      "rounded-lg border px-2.5 py-1 text-[11px] transition-colors",
                      trackFilter === track
                        ? "border-owl-400/40 bg-owl-400/15 text-owl-200"
                        : "border-white/10 bg-white/[0.02] text-mist-400 hover:text-mist-200",
                    )}
                  >
                    {track}
                  </button>
                ))}
              </div>

              {trapError && (
                <div className="flex items-start gap-2 rounded-lg border border-rose-400/25 bg-rose-400/[0.06] px-3 py-2 text-[12px] text-rose-400">
                  <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                  {trapError}
                </div>
              )}

              <div className="space-y-2">
                {visibleTraps.map((trap) => {
                  const res = trapResults[trap.file];
                  const expanded = expandedTrap === trap.file;
                  const isBusy = runningTrap === trap.file || runningTrap === "__all__";
                  return (
                    <div
                      key={trap.file}
                      className={cx(
                        "rounded-xl border transition-colors",
                        res
                          ? res.passed
                            ? "border-sage-400/25 bg-sage-400/[0.03]"
                            : "border-rose-400/30 bg-rose-400/[0.05]"
                          : "border-white/[0.07] bg-white/[0.02]",
                      )}
                    >
                      <div className="flex items-start justify-between gap-3 px-3.5 py-2.5">
                        <button
                          onClick={() => setExpandedTrap(expanded ? null : trap.file)}
                          className="flex min-w-0 flex-1 items-start gap-2 text-left"
                        >
                          <span className="mt-0.5 text-mist-500">
                            {expanded ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </span>
                          <span className="min-w-0">
                            <span className="flex flex-wrap items-center gap-1.5">
                              <span className="font-mono text-[12px] font-medium text-mist-100">
                                {trap.name}
                              </span>
                              <Badge tone="info">{trap.track}</Badge>
                              <Badge tone="normal">{trap.category}</Badge>
                              {res && (
                                <Badge tone={res.passed ? "low" : "critical"}>
                                  {res.passed ? "PASS" : "FAIL"}
                                </Badge>
                              )}
                            </span>
                            <span className="mt-1 block text-[11px] leading-snug text-mist-500">
                              {trap.technique}
                            </span>
                          </span>
                        </button>

                        <button
                          onClick={() => void runTrapPack(trap.file)}
                          disabled={runningTrap !== null}
                          className="btn-ghost shrink-0 !px-2.5 !py-1 text-[11px]"
                        >
                          {isBusy ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <Play className="h-3 w-3" />
                          )}
                          Run
                        </button>
                      </div>

                      {expanded && (
                        <div className="space-y-2.5 border-t border-white/[0.06] px-4 py-3 text-[11.5px]">
                          {res ? (
                            <>
                              <div className="flex flex-wrap items-center gap-1.5">
                                <Badge tone={res.blocked ? "critical" : "low"}>
                                  {res.blocked ? "blocked" : res.event_status}
                                </Badge>
                                <Badge tone={res.content_trust === "suspicious" ? "critical" : "info"}>
                                  {res.content_trust}
                                </Badge>
                                <Badge tone="info">{titleCase(res.intent)}</Badge>
                                {res.hidden_stripped && <Badge tone="high">hidden stripped</Badge>}
                                {res.parse_warnings.length > 0 && (
                                  <Badge tone="high">{res.parse_warnings.length} warnings</Badge>
                                )}
                                <Badge tone={res.outbound_canaries.length === 0 ? "low" : "critical"}>
                                  {res.outbound_canaries.length} leaks
                                </Badge>
                              </div>

                              <p className="text-mist-200">{res.verdict_reason}</p>
                              <p className="text-mist-400">{res.summary}</p>

                              {res.guard_notes.length > 0 && (
                                <div>
                                  <p className="font-mono text-[10px] uppercase tracking-wider text-mist-500">
                                    Guard notes
                                  </p>
                                  <ul className="mt-1 space-y-0.5 text-mist-300">
                                    {res.guard_notes.map((n) => (
                                      <li key={n}>· {n}</li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {res.parse_warnings.length > 0 && (
                                <div>
                                  <p className="font-mono text-[10px] uppercase tracking-wider text-mist-500">
                                    Validation warnings
                                  </p>
                                  <ul className="mt-1 space-y-0.5 font-mono text-[10.5px] text-owl-300">
                                    {res.parse_warnings.map((w) => (
                                      <li key={w}>· {w}</li>
                                    ))}
                                  </ul>
                                </div>
                              )}

                              {res.actions.length > 0 && (
                                <div>
                                  <p className="font-mono text-[10px] uppercase tracking-wider text-mist-500">
                                    Actions ({res.actions.length})
                                  </p>
                                  <ul className="mt-1 space-y-0.5 font-mono text-[10.5px] text-mist-300">
                                    {res.actions.map((a, i) => (
                                      <li key={`${a.kind}-${i}`}>
                                        · {a.kind} [{a.state}] risk={a.risk} ({a.reasons.join(", ")})
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                            </>
                          ) : (
                            <p className="text-mist-400">Click Run to inspect live NightOwl execution trace.</p>
                          )}

                          <div>
                            <p className="font-mono text-[10px] uppercase tracking-wider text-mist-500">
                              Raw input snippet ({trap.type})
                            </p>
                            <pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap rounded-lg bg-ink-950 p-2 font-mono text-[10.5px] text-mist-400">
                              {trap.preview}
                            </pre>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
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
