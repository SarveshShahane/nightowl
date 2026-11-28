"""Temporal expression parsing.

Deterministic and testable: "Wednesday afternoon" must resolve to the same
concrete window every time, and an ambiguous expression must be reported as
ambiguous rather than guessed at with false confidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
    "mon": 0,
    "tue": 1,
    "tues": 1,
    "wed": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}

PARTS_OF_DAY = {
    "morning": time(9, 0),
    "late morning": time(10, 30),
    "noon": time(12, 0),
    "lunch": time(12, 30),
    "afternoon": time(14, 0),
    "late afternoon": time(16, 0),
    "evening": time(17, 30),
    "eod": time(17, 0),
    "end of day": time(17, 0),
}

MONTHS = {
    name: index
    for index, name in enumerate(
        [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ],
        start=1,
    )
}

TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.I)
TIME_24_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
WEEKDAY_RE = re.compile(r"\b(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b", re.I)
PART_RE = re.compile(r"\b(" + "|".join(PARTS_OF_DAY) + r")\b", re.I)
RELATIVE_RE = re.compile(r"\b(today|tomorrow|tonight|next week|this week|next month)\b", re.I)
MONTH_DAY_RE = re.compile(
    r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I
)
DURATION_RE = re.compile(r"\b(\d{1,3})\s*(min|mins|minutes|hour|hours|hr|hrs)\b", re.I)
MEETING_VERB_RE = re.compile(
    r"\b(meet|meeting|call|sync|catch up|available|availability|free|schedule|book|huddle)\b",
    re.I,
)
NEGATION_BEFORE_RE = re.compile(r"\b(before|ahead of|prior to|by)\s*$", re.I)


@dataclass
class TimeWindow:
    start: datetime
    end: datetime
    confidence: float
    evidence: str


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _at(day: datetime, t: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day.date(), t, tzinfo=tz)


def _next_weekday(now: datetime, target: int, *, allow_today: bool = True) -> datetime:
    delta = (target - now.weekday()) % 7
    if delta == 0 and not allow_today:
        delta = 7
    return now + timedelta(days=delta)


def detect_duration_minutes(text: str, default: int = 45) -> int:
    match = DURATION_RE.search(text)
    if not match:
        return default
    value = int(match.group(1))
    unit = match.group(2).lower()
    minutes = value * 60 if unit.startswith("h") else value
    return max(15, min(minutes, 240))


def parse_window(text: str, now: datetime, tz_name: str = "UTC") -> TimeWindow | None:
    """Resolve an explicit day+time expression into a concrete window.

    Returns None when nothing explicit is present (the caller must treat that as
    ambiguity, not as "any time is fine").
    """
    tz = _tz(tz_name)
    local_now = now.astimezone(tz)
    lowered = text.lower()

    day: datetime | None = None
    confidence = 0.55

    weekday_match = _best_weekday_match(lowered)
    relative_match = RELATIVE_RE.search(lowered)
    month_match = MONTH_DAY_RE.search(lowered)

    if weekday_match:
        target = WEEKDAYS[weekday_match.group(1).lower()]
        day = _next_weekday(local_now, target, allow_today=("next" not in lowered))
        confidence += 0.2
    elif month_match:
        month = MONTHS[month_match.group(1).lower()]
        day_num = int(month_match.group(2))
        year = local_now.year
        try:
            day = datetime(year, month, day_num, tzinfo=tz)
        except ValueError:
            return None
        if day.date() < local_now.date():
            day = datetime(year + 1, month, day_num, tzinfo=tz)
        confidence += 0.2
    elif relative_match:
        token = relative_match.group(1).lower()
        if token in ("today", "tonight"):
            day = local_now
        elif token == "tomorrow":
            day = local_now + timedelta(days=1)
        elif token in ("next week", "this week"):
            day = _next_weekday(local_now, 1, allow_today=False)
            confidence -= 0.1
        elif token == "next month":
            day = local_now + timedelta(days=30)
            confidence -= 0.15

    explicit_time: time | None = None
    time_match = TIME_RE.search(lowered)
    if time_match:
        hour = int(time_match.group(1)) % 12
        minute = int(time_match.group(2) or 0)
        if time_match.group(3).lower() == "pm":
            hour += 12
        explicit_time = time(hour, minute)
        confidence += 0.25
    else:
        time24 = TIME_24_RE.search(lowered)
        if time24:
            explicit_time = time(int(time24.group(1)), int(time24.group(2)))
            confidence += 0.25
        else:
            part = PART_RE.search(lowered)
            if part:
                explicit_time = PARTS_OF_DAY[part.group(1).lower()]
                confidence += 0.05

    if day is None and explicit_time is None:
        return None
    if day is None:
        day = local_now

    start_local = _at(day, explicit_time or time(10, 0), tz)
    if day.date() == local_now.date() and start_local < local_now:
        if explicit_time is None and relative_match is None:
            start_local += timedelta(days=7)
        else:
            return None

    duration = detect_duration_minutes(text)
    evidence = (weekday_match or month_match or relative_match or time_match or TIME_24_RE.search(lowered))
    return TimeWindow(
        start=start_local.astimezone(ZoneInfo("UTC")),
        end=(start_local + timedelta(minutes=duration)).astimezone(ZoneInfo("UTC")),
        confidence=min(0.95, confidence),
        evidence=(evidence.group(0) if evidence else "explicit time"),
    )


def _best_weekday_match(text: str) -> re.Match[str] | None:
    """Pick the weekday the user is proposing, not merely the first one mentioned.

    "before Friday, can we meet Wednesday afternoon" contains two weekdays. The
    deadline one is preceded by "before"; the proposed one follows a meeting
    verb. Choosing the first mention turns a Wednesday meeting into a Friday one.
    """
    matches = list(WEEKDAY_RE.finditer(text))
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]

    best: tuple[float, re.Match[str]] | None = None
    for index, match in enumerate(matches):
        before = text[max(0, match.start() - 60) : match.start()]
        after = text[match.end() : match.end() + 40]
        score = 0.0
        if MEETING_VERB_RE.search(before) or MEETING_VERB_RE.search(after):
            score += 3.0
        if NEGATION_BEFORE_RE.search(before):
            score -= 2.5
        if re.match(r"\s+(deadline|review|due|submission)", after, re.I):
            score -= 1.0
        score -= index * 0.1  # mild preference for the earliest mention
        if best is None or score > best[0]:
            best = (score, match)
    return best[1] if best else matches[0]


def parse_deadline(text: str, now: datetime, tz_name: str = "UTC") -> tuple[datetime | None, float]:
    """Extract a due date. Ambiguous deadlines return (None, 0.0)."""
    window = parse_window(text, now, tz_name)
    if window:
        return window.end, window.confidence

    tz = _tz(tz_name)
    local_now = now.astimezone(tz)
    lowered = text.lower()

    if re.search(r"\bnext week\b", lowered):
        return (local_now + timedelta(days=7)).replace(hour=17, minute=0), 0.4
    if re.search(r"\bthis week\b", lowered):
        friday = _next_weekday(local_now, 4)
        return friday.replace(hour=17, minute=0), 0.45
    if re.search(r"\bend of (the )?(week|month)\b", lowered):
        return (local_now + timedelta(days=3)).replace(hour=17, minute=0), 0.35
    return None, 0.0
