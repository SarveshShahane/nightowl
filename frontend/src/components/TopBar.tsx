import { RefreshCw, Sparkles } from "lucide-react";
import type { ViewId } from "./Sidebar";
import { cx } from "../lib/format";

const TITLES: Record<ViewId, { title: string; subtitle: string }> = {
  overview: { title: "Overview", subtitle: "What happened, what matters, what needs you" },
  communications: {
    title: "Communications",
    subtitle: "Cross-platform conversations, reconstructed",
  },
  calendar: { title: "Calendar", subtitle: "Time, meetings and preparation" },
  tasks: { title: "Tasks & Commitments", subtitle: "Work in flight and promises made" },
  memory: { title: "Memory", subtitle: "Everything NightOwl believes, with its evidence" },
  activity: { title: "Activity & Control", subtitle: "Approvals, policies, audit trail" },
};

export function TopBar({
  view,
  onSimulate,
  onRefresh,
  refreshing,
  autonomy,
}: {
  view: ViewId;
  onSimulate: () => void;
  onRefresh: () => void;
  refreshing: boolean;
  autonomy: boolean;
}) {
  const meta = TITLES[view];
  const today = new Intl.DateTimeFormat(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric",
  }).format(new Date());

  return (
    <header className="sticky top-0 z-20 border-b border-white/[0.06] bg-ink-950/80 backdrop-blur-xl">
      <div className="mx-auto flex w-full max-w-[1320px] items-center gap-4 px-5 py-4 lg:px-8">
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-[17px] font-semibold tracking-tight text-mist-100">
            {meta.title}
          </h1>
          <p className="truncate text-[12px] text-mist-500">{meta.subtitle}</p>
        </div>

        <span className="hidden text-[12px] text-mist-500 md:block">{today}</span>

        <span
          className={cx(
            "hidden items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] sm:flex",
            autonomy
              ? "border-sage-400/25 bg-sage-400/[0.08] text-sage-400"
              : "border-rose-400/25 bg-rose-400/[0.08] text-rose-400",
          )}
        >
          <span className="h-1.5 w-1.5 rounded-full bg-current" />
          {autonomy ? "Autonomy on" : "Stopped"}
        </span>

        <button
          onClick={onRefresh}
          className="btn-ghost !px-2.5 !py-2"
          aria-label="Refresh data"
          title="Refresh"
        >
          <RefreshCw className={cx("h-4 w-4", refreshing && "animate-spin")} />
        </button>

        <button onClick={onSimulate} className="btn-primary !py-2">
          <Sparkles className="h-4 w-4" />
          <span className="hidden sm:inline">Simulate event</span>
          <span className="sm:hidden">Simulate</span>
        </button>
      </div>
    </header>
  );
}
