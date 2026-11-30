import { useState } from "react";
import { Activity as ActivityIcon, Brain, CalendarDays, LayoutDashboard, ListChecks, MessagesSquare } from "lucide-react";
import { api } from "./services/api";
import { useApi } from "./lib/useApi";
import { Sidebar, type ViewId } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import { SimulateDrawer } from "./components/SimulateDrawer";
import { Overview } from "./features/Overview";
import { Communications } from "./features/Communications";
import { CalendarView } from "./features/CalendarView";
import { Tasks } from "./features/Tasks";
import { MemoryView } from "./features/MemoryView";
import { Activity } from "./features/Activity";
import { cx } from "./lib/format";

const MOBILE_NAV: { id: ViewId; label: string; icon: typeof LayoutDashboard }[] = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "communications", label: "Messages", icon: MessagesSquare },
  { id: "calendar", label: "Calendar", icon: CalendarDays },
  { id: "tasks", label: "Tasks", icon: ListChecks },
  { id: "memory", label: "Memory", icon: Brain },
  { id: "activity", label: "Control", icon: ActivityIcon },
];

export default function App() {
  const initialView = (() => {
    const param = new URLSearchParams(window.location.search).get("view");
    const allowed: ViewId[] = [
      "overview",
      "communications",
      "calendar",
      "tasks",
      "memory",
      "activity",
    ];
    return param && allowed.includes(param as ViewId) ? (param as ViewId) : "overview";
  })();
  const [view, setView] = useState<ViewId>(initialView);
  const [pulse, setPulse] = useState(0);
  const [simulateOpen, setSimulateOpen] = useState(false);

  const policies = useApi(api.policies, [pulse]);
  const approvals = useApi(api.approvals, [pulse]);

  const killSwitch = policies.data?.kill_switch ?? false;
  const pendingApprovals = approvals.data?.pending.length ?? 0;
  const refreshing = policies.loading || approvals.loading;

  const refresh = () => setPulse((value) => value + 1);

  const content = (() => {
    switch (view) {
      case "communications":
        return <Communications pulse={pulse} />;
      case "calendar":
        return <CalendarView pulse={pulse} />;
      case "tasks":
        return <Tasks pulse={pulse} />;
      case "memory":
        return <MemoryView pulse={pulse} />;
      case "activity":
        return <Activity pulse={pulse} />;
      default:
        return (
          <Overview
            pulse={pulse}
            onNavigate={setView}
            onOpenApprovals={() => setView("activity")}
          />
        );
    }
  })();

  return (
    <div className="flex min-h-screen bg-ink-950">
      <Sidebar
        view={view}
        onNavigate={setView}
        pendingApprovals={pendingApprovals}
        killSwitch={killSwitch}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar
          view={view}
          onSimulate={() => setSimulateOpen(true)}
          onRefresh={refresh}
          refreshing={refreshing}
          autonomy={!killSwitch}
        />

        <nav className="flex gap-1 overflow-x-auto border-b border-white/[0.06] px-3 py-2 lg:hidden">
          {MOBILE_NAV.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                onClick={() => setView(item.id)}
                className={cx(
                  "flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[11.5px]",
                  view === item.id
                    ? "bg-white/[0.07] text-mist-100"
                    : "text-mist-500 hover:text-mist-200",
                )}
              >
                <Icon className="h-3.5 w-3.5" />
                {item.label}
              </button>
            );
          })}
        </nav>

        <main className="mx-auto w-full max-w-[1320px] flex-1 px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          {content}
          <footer className="mt-10 flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-4 text-[10.5px] text-mist-600">
            <span>
              NightOwl · context before action, permission before execution, verification before
              completion.
            </span>
            <span className="font-mono">
              {policies.data?.user.timezone} · {policies.data?.user.working_hours.start}–
              {policies.data?.user.working_hours.end}
            </span>
          </footer>
        </main>
      </div>

      {simulateOpen && (
        <SimulateDrawer
          onClose={() => setSimulateOpen(false)}
          onDone={refresh}
        />
      )}
    </div>
  );
}
