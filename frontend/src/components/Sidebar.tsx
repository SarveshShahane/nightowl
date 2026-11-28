import {
  Activity,
  Brain,
  CalendarDays,
  LayoutDashboard,
  ListChecks,
  MessagesSquare,
  ShieldCheck,
} from "lucide-react";
import { cx } from "../lib/format";

export type ViewId =
  | "overview"
  | "communications"
  | "calendar"
  | "tasks"
  | "memory"
  | "activity";

const NAV: { id: ViewId; label: string; icon: typeof LayoutDashboard; hint: string }[] = [
  { id: "overview", label: "Overview", icon: LayoutDashboard, hint: "What matters now" },
  { id: "communications", label: "Communications", icon: MessagesSquare, hint: "Conversations" },
  { id: "calendar", label: "Calendar", icon: CalendarDays, hint: "Time and meetings" },
  { id: "tasks", label: "Tasks & Commitments", icon: ListChecks, hint: "Work and promises" },
  { id: "memory", label: "Memory", icon: Brain, hint: "What it knows" },
  { id: "activity", label: "Activity & Control", icon: ShieldCheck, hint: "Actions and limits" },
];

export function Sidebar({
  view,
  onNavigate,
  pendingApprovals,
  killSwitch,
}: {
  view: ViewId;
  onNavigate: (view: ViewId) => void;
  pendingApprovals: number;
  killSwitch: boolean;
}) {
  return (
    <aside className="sticky top-0 hidden h-screen w-[248px] shrink-0 flex-col border-r border-white/[0.06] bg-ink-950/95 px-4 py-6 lg:flex">
      <div className="flex items-center gap-3 px-2">
        <OwlMark />
        <div className="leading-tight">
          <p className="text-[15px] font-semibold tracking-tight text-mist-100">NightOwl</p>
          <p className="text-[10px] uppercase tracking-[0.18em] text-mist-500">Operations agent</p>
        </div>
      </div>

      <nav className="mt-8 space-y-1">
        {NAV.map((item) => {
          const Icon = item.icon;
          const active = view === item.id;
          return (
            <button
              key={item.id}
              onClick={() => onNavigate(item.id)}
              className={cx(
                "group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm transition-colors",
                active
                  ? "bg-white/[0.06] text-mist-100"
                  : "text-mist-400 hover:bg-white/[0.03] hover:text-mist-200",
              )}
            >
              <Icon className={cx("h-4 w-4", active ? "text-owl-400" : "text-mist-500")} />
              <span className="flex-1 truncate">{item.label}</span>
              {item.id === "activity" && pendingApprovals > 0 && (
                <span className="num rounded-full bg-owl-400 px-1.5 py-0.5 text-[10px] font-semibold text-ink-950">
                  {pendingApprovals}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="mt-auto space-y-3 px-2">
        <div
          className={cx(
            "rounded-xl border px-3 py-2.5",
            killSwitch
              ? "border-rose-400/30 bg-rose-400/[0.07]"
              : "border-white/[0.06] bg-white/[0.02]",
          )}
        >
          <div className="flex items-center gap-2">
            <span
              className={cx(
                "h-1.5 w-1.5 rounded-full",
                killSwitch ? "bg-rose-400" : "bg-sage-400 animate-pulse",
              )}
            />
            <p className="text-[11px] font-medium text-mist-200">
              {killSwitch ? "Execution stopped" : "Autonomy active"}
            </p>
          </div>
          <p className="mt-1 text-[10px] leading-relaxed text-mist-500">
            {killSwitch ? "Kill switch engaged by you." : "Policy-controlled, fully audited."}
          </p>
        </div>
        <p className="flex items-center gap-1.5 text-[10px] text-mist-600">
          <Activity className="h-3 w-3" />
          Local demo · mock providers
        </p>
      </div>
    </aside>
  );
}

function OwlMark() {
  return (
    <span className="relative flex h-10 w-10 items-center justify-center rounded-xl bg-owl-400/10 ring-1 ring-inset ring-owl-400/25">
      <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" aria-hidden="true">
        <path
          d="M4.5 6.2 7 9.1M19.5 6.2 17 9.1"
          stroke="#f6b545"
          strokeWidth="1.6"
          strokeLinecap="round"
        />
        <path
          d="M12 4.2c4 0 6.6 2.8 6.6 6.9 0 4.4-2.9 8.7-6.6 8.7s-6.6-4.3-6.6-8.7c0-4.1 2.6-6.9 6.6-6.9Z"
          stroke="#f6b545"
          strokeWidth="1.5"
        />
        <circle cx="9.5" cy="10.6" r="1.35" fill="#f6b545" />
        <circle cx="14.5" cy="10.6" r="1.35" fill="#f6b545" />
        <path d="M12 13.1l1.1 1.5h-2.2L12 13.1Z" fill="#f6b545" opacity="0.85" />
      </svg>
    </span>
  );
}
