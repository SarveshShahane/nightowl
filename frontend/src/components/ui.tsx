import type { ReactNode } from "react";
import { AlertTriangle, Loader2, ShieldAlert, Sparkles } from "lucide-react";
import { cx, initials, SEVERITY_STYLES, titleCase } from "../lib/format";

export function Panel({
  children,
  className,
  as: Tag = "section",
}: {
  children: ReactNode;
  className?: string;
  as?: "section" | "div" | "article";
}) {
  return <Tag className={cx("panel", className)}>{children}</Tag>;
}

export function SectionHeader({
  title,
  subtitle,
  action,
}: {
  title: string;
  subtitle?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <h2 className="text-[15px] font-semibold text-mist-100">{title}</h2>
        {subtitle && <p className="mt-1 text-[13px] leading-relaxed text-mist-400">{subtitle}</p>}
      </div>
      {action}
    </div>
  );
}

export function Badge({
  children,
  tone = "info",
  dot = false,
  className,
}: {
  children: ReactNode;
  tone?: string;
  dot?: boolean;
  className?: string;
}) {
  return (
    <span className={cx("pill", SEVERITY_STYLES[tone] ?? SEVERITY_STYLES.info, className)}>
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

export function Stat({
  label,
  value,
  hint,
  accent = "text-mist-100",
}: {
  label: string;
  value: number | string;
  hint?: string;
  accent?: string;
}) {
  return (
    <div className="panel px-4 py-4">
      <p className="label">{label}</p>
      <p className={cx("mt-2 num text-2xl font-semibold", accent)}>{value}</p>
      {hint && <p className="mt-1 text-[11px] text-mist-500">{hint}</p>}
    </div>
  );
}

export function Empty({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-1 rounded-xl border border-dashed border-white/10 px-6 py-10 text-center">
      <p className="text-sm text-mist-300">{title}</p>
      {hint && <p className="text-xs text-mist-500">{hint}</p>}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 px-1 py-10 text-sm text-mist-400">
      <Loader2 className="h-4 w-4 animate-spin text-owl-400" />
      {label}…
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="flex flex-col gap-3 rounded-xl border border-rose-400/20 bg-rose-400/5 px-4 py-4">
      <div className="flex items-center gap-2 text-sm text-rose-400">
        <ShieldAlert className="h-4 w-4" />
        Could not reach the NightOwl API
      </div>
      <p className="font-mono text-[11px] leading-relaxed text-mist-400">{message}</p>
      <p className="text-xs text-mist-500">
        Start the backend with <code className="font-mono text-mist-300">uvicorn app.main:app --reload</code>{" "}
        from <code className="font-mono text-mist-300">backend/</code>.
      </p>
      {onRetry && (
        <button className="btn-ghost w-fit" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function Toggle({
  checked,
  onChange,
  disabled,
  label,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  disabled?: boolean;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cx(
        "relative h-6 w-11 shrink-0 rounded-full border transition-colors",
        checked ? "border-owl-400/40 bg-owl-400/80" : "border-white/10 bg-white/10",
        disabled && "opacity-40",
      )}
    >
      <span
        className={cx(
          "absolute top-0.5 h-4.5 w-4.5 rounded-full bg-ink-950 transition-transform",
          checked ? "translate-x-[22px]" : "translate-x-[3px]",
        )}
        style={{ height: 18, width: 18 }}
      />
    </button>
  );
}

export function Avatar({ name, tone = "owl" }: { name?: string | null; tone?: "owl" | "mist" }) {
  return (
    <span
      className={cx(
        "flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold",
        tone === "owl"
          ? "bg-owl-400/15 text-owl-300 ring-1 ring-inset ring-owl-400/25"
          : "bg-white/5 text-mist-300 ring-1 ring-inset ring-white/10",
      )}
    >
      {initials(name)}
    </span>
  );
}

export function Confidence({ value, className }: { value: number; className?: string }) {
  const percent = Math.round(value * 100);
  return (
    <span className={cx("inline-flex items-center gap-2", className)}>
      <span className="h-1 w-14 overflow-hidden rounded-full bg-white/10">
        <span
          className={cx(
            "block h-full rounded-full",
            percent >= 85 ? "bg-sage-400" : percent >= 65 ? "bg-owl-400" : "bg-mist-400",
          )}
          style={{ width: `${Math.min(100, percent)}%` }}
        />
      </span>
      <span className="num text-[11px] text-mist-400">{percent}%</span>
    </span>
  );
}

export function StateChip({ state }: { state: string }) {
  const tone =
    state === "succeeded" || state === "verified" || state === "completed"
      ? "sage"
      : state === "awaiting_approval" || state === "recovering" || state === "waiting"
        ? "high"
        : state === "escalated" || state === "failed" || state === "cancelled" || state === "rejected"
          ? "critical"
          : "info";
  return <Badge tone={tone}>{titleCase(state)}</Badge>;
}

const REASON_LABELS: Record<string, string> = {
  "policy.kill_switch_active": "Kill switch is engaged",
  "policy.outbound_blocked": "Outbound messaging is blocked by policy",
  "policy.recipient_blocked": "Recipient is on your block list",
  "policy.private_documents_protected": "Private documents may not be shared automatically",
  "policy.high_risk_requires_approval": "High-risk actions always need you",
  "policy.outside_working_hours": "Outside your working hours",
  "policy.protects_focus_time": "Would overlap protected focus time",
  "policy.daily_autonomous_limit_reached": "Daily autonomous limit reached",
  "policy.request_ambiguity_requires_confirmation": "The request did not agree a concrete time",
  "policy.all_checks_passed": "All policy checks passed",
  "risk.external_recipient": "Recipient is outside your organisation",
  "risk.protected_recipient": "Recipient is on your protected list",
  "policy.protected_recipient_requires_approval": "Protected people always need your approval",
  "risk.sensitive_content": "Message contains sensitive language",
  "risk.confidential_data": "Linked to confidential material",
  "risk.multi_party_cancellation": "Would cancel a multi-person meeting",
  "risk.large_meeting": "Large number of attendees",
  "autonomy.ceiling_applied": "Above your autonomy ceiling",
  "autonomy.routine_ack": "Routine acknowledgement",
  "autonomy.scheduling_approval_required": "Scheduling needs approval by your policy",
  "high_risk": "High risk",
  quiet_hours: "Quiet hours",
  focus_time: "Focus time",
  daily_limit: "Daily limit",
  kill_switch: "Kill switch",
  blocked_recipients: "Blocked recipient",
  private_documents: "Private documents",
  "overlaps_focus_block": "Overlaps focus time",
  "outside_requested_window": "Outside the requested window",
  "matches_requested_window": "Matches the requested window",
};

export function reasonLabel(code: string) {
  return REASON_LABELS[code] ?? titleCase(code.replace(/^(policy|risk|autonomy)\./, ""));
}

export function ReasonList({ reasons }: { reasons: string[] }) {
  if (!reasons.length) return null;
  return (
    <ul className="mt-2 space-y-1">
      {reasons.map((reason) => (
        <li key={reason} className="flex items-start gap-2 text-[12px] leading-relaxed text-mist-400">
          <Sparkles className="mt-0.5 h-3 w-3 shrink-0 text-owl-400/70" />
          <span>{reasonLabel(reason)}</span>
        </li>
      ))}
    </ul>
  );
}

export function WarningNote({ children }: { children: ReactNode }) {
  return (
    <div className="flex items-start gap-2 rounded-lg border border-owl-400/20 bg-owl-400/[0.06] px-3 py-2 text-[12px] leading-relaxed text-owl-300">
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>{children}</span>
    </div>
  );
}
