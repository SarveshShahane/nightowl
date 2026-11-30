/** Formatting helpers. Everything the user sees is in their own timezone. */

export function cx(...values: (string | false | null | undefined)[]) {
  return values.filter(Boolean).join(" ");
}

const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat(undefined, { weekday: "short", month: "short", day: "numeric" });
const fullFmt = new Intl.DateTimeFormat(undefined, {
  weekday: "long",
  month: "long",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
});
const clockFmt = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });

export function parseDate(value?: string | null): Date | null {
  if (!value) return null;
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function formatTime(value?: string | null) {
  const date = parseDate(value);
  return date ? timeFmt.format(date) : "—";
}

export function formatDay(value?: string | null) {
  const date = parseDate(value);
  return date ? dayFmt.format(date) : "—";
}

export function formatFull(value?: string | null) {
  const date = parseDate(value);
  return date ? fullFmt.format(date) : "—";
}

export function formatClock(value?: string | null) {
  const date = parseDate(value);
  return date ? clockFmt.format(date) : "—";
}

export function relativeTime(value?: string | null) {
  const date = parseDate(value);
  if (!date) return "—";
  const diffMs = date.getTime() - Date.now();
  const abs = Math.abs(diffMs);
  const minutes = Math.round(abs / 60000);
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  if (minutes < 1) return "just now";
  if (minutes < 60) return rtf.format(Math.round(diffMs / 60000), "minute");
  const hours = Math.round(minutes / 60);
  if (hours < 24) return rtf.format(Math.round(diffMs / 3600000), "hour");
  const days = Math.round(hours / 24);
  if (days < 30) return rtf.format(Math.round(diffMs / 86400000), "day");
  return formatDay(value);
}

export function dayKey(value?: string | null) {
  const date = parseDate(value);
  if (!date) return "unscheduled";
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function isSameDay(a: Date, b: Date) {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

export function titleCase(value: string) {
  return value
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (character) => character.toUpperCase());
}

export function initials(name?: string | null) {
  if (!name) return "··";
  return name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase())
    .join("");
}

export const SEVERITY_STYLES: Record<string, string> = {
  critical: "text-rose-400 border-rose-400/30 bg-rose-400/10",
  high: "text-owl-300 border-owl-400/30 bg-owl-400/10",
  warning: "text-owl-300 border-owl-400/30 bg-owl-400/10",
  normal: "text-sky-400 border-sky-400/30 bg-sky-400/10",
  info: "text-mist-300 border-white/10 bg-white/5",
  error: "text-rose-400 border-rose-400/30 bg-rose-400/10",
  medium: "text-owl-300 border-owl-400/30 bg-owl-400/10",
  low: "text-sage-400 border-sage-400/30 bg-sage-400/10",
};

export const CATEGORY_META: Record<string, { label: string; tone: string }> = {
  observe: { label: "Observed", tone: "text-sky-400" },
  understand: { label: "Understood", tone: "text-violet-400" },
  remember: { label: "Remembered", tone: "text-sage-400" },
  anticipate: { label: "Anticipated", tone: "text-owl-300" },
  decide: { label: "Decided", tone: "text-owl-300" },
  execute: { label: "Executed", tone: "text-sky-400" },
  verify: { label: "Verified", tone: "text-sage-400" },
  learn: { label: "Learned", tone: "text-violet-400" },
  policy: { label: "Policy", tone: "text-owl-300" },
  security: { label: "Security", tone: "text-rose-400" },
};
