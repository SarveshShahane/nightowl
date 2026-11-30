"""Temporal expression parsing.

Deterministic and testable: "Wednesday afternoon" must resolve to the same
concrete window every time, and an ambiguous expression must be reported as
ambiguous rather than guessed at with false confidence.
"""

from __future__ import annotations

import calendar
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
    **{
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
    },
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.I)
TIME_24_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
WEEKDAY_RE = re.compile(r"\b(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b", re.I)
PART_RE = re.compile(r"\b(" + "|".join(PARTS_OF_DAY) + r")\b", re.I)
RELATIVE_RE = re.compile(r"\b(today|tomorrow|tonight|next week|this week|next month)\b", re.I)
MONTH_DAY_RE = re.compile(
    r"\b(" + _MONTH_PATTERN + r")\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b", re.I
)
DAY_MONTH_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+(" + _MONTH_PATTERN + r")(?:,?\s+(20\d{2}))?\b", re.I
)
ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b")
SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(20\d{2}))?\b")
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
    day_month_match = DAY_MONTH_RE.search(lowered)
    iso_match = ISO_DATE_RE.search(lowered)
    slash_match = SLASH_DATE_RE.search(lowered)

    if iso_match:
        try:
            day = datetime(
                int(iso_match.group(1)),
                int(iso_match.group(2)),
                int(iso_match.group(3)),
                tzinfo=tz,
            )
            confidence += 0.25
        except ValueError:
            day = None
    if day is None and slash_match:
        try:
            month_num = int(slash_match.group(1))
            day_num = int(slash_match.group(2))
            year = int(slash_match.group(3)) if slash_match.group(3) else local_now.year
            candidate = datetime(year, month_num, day_num, tzinfo=tz)
            if not slash_match.group(3) and candidate.date() < local_now.date():
                candidate = datetime(year + 1, month_num, day_num, tzinfo=tz)
            day = candidate
            confidence += 0.2
        except ValueError:
            day = None
    if day is None and (month_match or day_month_match):
        if month_match:
            month = MONTHS[month_match.group(1).lower()]
            day_num = int(month_match.group(2))
            explicit_year = int(month_match.group(3)) if month_match.group(3) else None
        else:
            assert day_month_match is not None
            day_num = int(day_month_match.group(1))
            month = MONTHS[day_month_match.group(2).lower()]
            explicit_year = int(day_month_match.group(3)) if day_month_match.group(3) else None
        year = explicit_year or local_now.year
        try:
            day = datetime(year, month, day_num, tzinfo=tz)
        except ValueError:
            return None
        if not explicit_year and day.date() < local_now.date():
            day = datetime(year + 1, month, day_num, tzinfo=tz)
        confidence += 0.25 if explicit_year else 0.2
    elif day is None and weekday_match:
        target = WEEKDAYS[weekday_match.group(1).lower()]
        day = _next_weekday(local_now, target, allow_today=("next" not in lowered))
        confidence += 0.2
    elif day is None and relative_match:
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
    evidence = (
        iso_match
        or slash_match
        or month_match
        or day_month_match
        or weekday_match
        or relative_match
        or time_match
        or TIME_24_RE.search(lowered)
    )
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
        return (local_now + timedelta(days=7)).replace(hour=17, minute=0, second=0, microsecond=0), 0.4
    if re.search(r"\bthis week\b", lowered):
        friday = _next_weekday(local_now, 4)
        return friday.replace(hour=17, minute=0, second=0, microsecond=0), 0.45
    if re.search(r"\bend of (the )?week\b", lowered):
        friday = _next_weekday(local_now, 4)
        return friday.replace(hour=17, minute=0, second=0, microsecond=0), 0.45
    if re.search(r"\bend of (the )?month\b", lowered):
        last_day = calendar.monthrange(local_now.year, local_now.month)[1]
        return local_now.replace(day=last_day, hour=17, minute=0, second=0, microsecond=0), 0.4
    return None, 0.0
