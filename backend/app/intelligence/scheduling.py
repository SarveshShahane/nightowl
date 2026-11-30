"""Scheduling intelligence.

A free slot is not a suitable slot. This engine scores candidate times against
working hours, existing commitments, buffers, focus protection, attendee
timezones and the requested window. It is deterministic, so a scheduling
decision can be explained and replayed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.core import constants as C
from app.core.dates import format_dt

GRID_MINUTES = 15


@dataclass
class BusyBlock:
    start: datetime
    end: datetime
    label: str = ""
    kind: str = "meeting"  # meeting | focus | personal


@dataclass
class Slot:
    starts_at: datetime
    ends_at: datetime
    score: float
    reasons: list[str] = field(default_factory=list)
    timezone: str = "UTC"

    def as_dict(self) -> dict:
        return {
            "starts_at": self.starts_at.isoformat(),
            "ends_at": self.ends_at.isoformat(),
            "score": round(self.score, 2),
            "reasons": self.reasons,
            "timezone": self.timezone,
        }


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def find_slots(
    *,
    now: datetime,
    timezone_name: str,
    working_hours_start: str = "09:00",
    working_hours_end: str = "18:00",
    duration_minutes: int = 45,
    preferred_window: tuple[datetime, datetime] | None = None,
    busy: list[BusyBlock] | None = None,
    buffer_minutes: int = 10,
    attendee_timezones: list[str] | None = None,
    attendee_working_hours: tuple[str, str] = ("09:00", "17:00"),
    horizon_days: int = 7,
    limit: int = 3,
    lunch_guard: tuple[str, str] = ("12:00", "13:00"),
) -> list[Slot]:
    busy = busy or []
    tz = _tz(timezone_name)
    local_now = _as_utc(now).astimezone(tz)
    duration = timedelta(minutes=duration_minutes)

    # Never let the horizon truncate the day the user actually asked for: a
    # request three weeks out must still be schedulable.
    if preferred_window:
        requested_date = _as_utc(preferred_window[0]).astimezone(tz).date()
        horizon_days = max(horizon_days, (requested_date - local_now.date()).days + 1)

    horizon_end = local_now + timedelta(days=horizon_days)

    def parse_hhmm(value: str) -> time:
        hour, minute = value.split(":")
        return time(int(hour), int(minute))

    work_start = parse_hhmm(working_hours_start)
    work_end = parse_hhmm(working_hours_end)
    lunch_start, lunch_end = parse_hhmm(lunch_guard[0]), parse_hhmm(lunch_guard[1])
    attendee_start, attendee_end = parse_hhmm(attendee_working_hours[0]), parse_hhmm(attendee_working_hours[1])

    candidates: list[Slot] = []
    day = local_now.date()

    while day <= horizon_end.date():
        weekday = day.weekday()
        if weekday < 5:  # weekdays only; weekend work requires explicit approval
            cursor = datetime.combine(day, work_start, tzinfo=tz)
            day_end = datetime.combine(day, work_end, tzinfo=tz)

            while cursor + duration <= day_end:
                slot_start = cursor
                slot_end = cursor + duration
                start_utc = slot_start.astimezone(timezone.utc)
                end_utc = slot_end.astimezone(timezone.utc)
                reasons: list[str] = []
                score = 50.0

                if start_utc <= _as_utc(now) + timedelta(hours=2):
                    cursor += timedelta(minutes=GRID_MINUTES)
                    continue  # too soon: invites need lead time

                # Focus and personal blocks are preferences, not commitments:
                # they down-rank a slot below, they do not remove it. Only real
                # meetings veto a candidate.
                conflict = next(
                    (
                        block
                        for block in busy
                        if block.kind != "focus"
                        and overlaps(
                            start_utc - timedelta(minutes=buffer_minutes),
                            end_utc + timedelta(minutes=buffer_minutes),
                            _as_utc(block.start),
                            _as_utc(block.end),
                        )
                    ),
                    None,
                )
                if conflict:
                    cursor += timedelta(minutes=GRID_MINUTES)
                    continue

                # Focus protection is a preference, not a veto.
                focus_hit = next(
                    (
                        block
                        for block in busy
                        if block.kind == "focus" and overlaps(start_utc, end_utc, _as_utc(block.start), _as_utc(block.end))
                    ),
                    None,
                )
                if focus_hit:
                    score -= 25
                    reasons.append("overlaps_focus_block")

                # Lunch is protected: schedule around it when possible.
                lunch_hit = overlaps(
                    slot_start.time(), slot_end.time(), lunch_start, lunch_end
                )
                if lunch_hit:
                    score -= 8
                    reasons.append("overlaps_lunch")

                # Attendee timezones must be inside their working hours.
                if attendee_timezones:
                    for attendee_tz in attendee_timezones:
                        atz = _tz(attendee_tz)
                        local_start = slot_start.astimezone(atz).time()
                        local_end = slot_end.astimezone(atz).time()
                        if not (attendee_start <= local_start and local_end <= attendee_end):
                            # Attending at 19:00 their time is not a real option.
                            score -= 60
                            reasons.append(f"outside_{attendee_tz}_hours")
                        if slot_start.astimezone(atz).weekday() >= 5:
                            score -= 20
                            reasons.append("attendee_weekend")

                # Preference alignment with the requested window.
                if preferred_window:
                    pref_start, pref_end = (_as_utc(v) for v in preferred_window)
                    if start_utc >= pref_start and end_utc <= pref_end:
                        score += 40
                        reasons.append("matches_requested_window")
                    elif overlaps(start_utc, end_utc, pref_start, pref_end):
                        score += 15
                        reasons.append("partially_matches_requested_window")
                    else:
                        # Still a candidate: shifting within the day is negotiation,
                        # and the scoring below keeps in-window slots ahead of it.
                        score -= 20
                        reasons.append("outside_requested_window")

                # Mild preference for mid-morning and early afternoon.
                hour = slot_start.hour
                if 9 <= hour <= 11:
                    score += 6
                elif 13 <= hour <= 15:
                    score += 4

                # Earlier days are better when everything else is equal.
                days_out = (start_utc.date() - local_now.date()).days
                score -= days_out * 2.5

                candidates.append(
                    Slot(starts_at=start_utc, ends_at=end_utc, score=score, reasons=reasons, timezone=timezone_name)
                )
                cursor += timedelta(minutes=30)
        day += timedelta(days=1)

    # The day the user asked for wins over a better-scoring day elsewhere: a
    # fantastic Tuesday slot is not an answer to "Wednesday afternoon". If that
    # day is full, later days are a fair counter-offer; earlier days never are.
    if preferred_window:
        pref_start = _as_utc(preferred_window[0])
        pref_end = pref_start + duration
        if pref_start > _as_utc(now) + timedelta(hours=2) and not any(
            abs((s.starts_at - pref_start).total_seconds()) < 60 for s in candidates
        ):
            conflict = next(
                (
                    block
                    for block in busy
                    if block.kind != "focus"
                    and overlaps(
                        pref_start - timedelta(minutes=buffer_minutes),
                        pref_end + timedelta(minutes=buffer_minutes),
                        _as_utc(block.start),
                        _as_utc(block.end),
                    )
                ),
                None,
            )
            if not conflict:
                pref_local_start = pref_start.astimezone(tz)
                pref_local_end = pref_end.astimezone(tz)
                in_hours = (
                    pref_local_start.weekday() < 5
                    and work_start <= pref_local_start.time()
                    and pref_local_end.time() <= work_end
                )
                reasons = ["matches_requested_window"]
                score = 90.0
                if not in_hours:
                    reasons.append("outside_working_hours")
                    score -= 15.0
                if any(
                    block.kind == "focus"
                    and overlaps(pref_start, pref_end, _as_utc(block.start), _as_utc(block.end))
                    for block in busy
                ):
                    reasons.append("overlaps_focus_block")
                    score -= 25.0
                if attendee_timezones:
                    for attendee_tz in attendee_timezones:
                        atz = _tz(attendee_tz)
                        if not (
                            attendee_start <= pref_start.astimezone(atz).time()
                            and pref_end.astimezone(atz).time() <= attendee_end
                        ):
                            score -= 60
                            reasons.append(f"outside_{attendee_tz}_hours")
                candidates.append(
                    Slot(
                        starts_at=pref_start,
                        ends_at=pref_end,
                        score=score,
                        reasons=reasons,
                        timezone=timezone_name,
                    )
                )

        preferred_day = _as_utc(preferred_window[0]).astimezone(tz).date()
        same_day = [slot for slot in candidates if slot.starts_at.astimezone(tz).date() == preferred_day]
        if same_day:
            candidates = same_day
        else:
            later = [
                slot
                for slot in candidates
                if slot.starts_at.astimezone(tz).date() >= preferred_day
            ]
            if later:
                candidates = later

    candidates.sort(key=lambda s: (-s.score, s.starts_at))
    return candidates[:limit]


def describe_slot(slot: Slot, display_tz: str) -> str:
    local = slot.starts_at.astimezone(_tz(display_tz))
    return format_dt(local, "%a %b %-d, %-I:%M %p")
