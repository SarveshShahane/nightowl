"""Understanding: temporal parsing, intent classification, scheduling constraints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.core import constants as C
from app.core.dates import format_dt
from app.db.models import Commitment, Meeting
from app.db.session import get_db
from app.intelligence import heuristic
from app.intelligence.prioritization import attention
from app.intelligence.scheduling import BusyBlock, Slot, describe_slot, find_slots
from app.intelligence.temporal import _best_weekday_match, parse_deadline, parse_window
from app.main import app

NOW = datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)  # Tue 04:00 New York
TZ = "America/New_York"


def local(value: datetime) -> str:
    return value.astimezone(ZoneInfo(TZ)).strftime("%a %H:%M")


def test_prefers_the_proposed_weekday_over_a_deadline_mention():
    text = (
        "Lumen Labs sync before Friday. We need to discuss the integration before Friday. "
        "Can we meet Wednesday afternoon?"
    )
    assert _best_weekday_match(text.lower()).group(0) == "wednesday"
    window = parse_window(text, NOW, TZ)
    assert window is not None
    assert "Wed" in local(window.start)
    assert window.start.astimezone(ZoneInfo(TZ)).hour == 14


def test_explicit_time_is_parsed_and_converted_to_utc():
    window = parse_window("Can we speak Thursday at 3pm?", NOW, TZ)
    assert window is not None
    assert window.start.astimezone(ZoneInfo(TZ)).strftime("%a %H:%M") == "Thu 15:00"
    assert window.start.tzinfo is not None


def test_ambiguous_text_returns_no_window():
    assert parse_window("We should catch up at some point.", NOW, TZ) is None


def test_deadline_from_weekday():
    deadline, confidence = parse_deadline("I'll send the docs by Tuesday.", NOW, TZ)
    assert deadline is not None
    assert deadline.astimezone(ZoneInfo(TZ)).strftime("%a") == "Tue"
    assert confidence > 0


def test_meeting_intent_and_commitment_extraction():
    analysis = heuristic.analyze(
        subject="API docs",
        body=(
            "Hi Avery, can you send the final API documentation to me by Tuesday? "
            "I'll get the dataset to you by end of week."
        ),
        sender="priya@northwind.dev",
        now=NOW,
        timezone=TZ,
    )
    assert analysis.intent in ("task_assignment", "commitment")
    assert analysis.requires_response is True
    directions = {signal.direction for signal in analysis.commitments}
    assert "user_owes" in directions


def test_scheduling_skips_conflicts_and_prefers_requested_day():
    window = parse_window("Can we meet Wednesday afternoon?", NOW, TZ)
    busy = [
        BusyBlock(
            start=datetime(2026, 11, 25, 19, 0, tzinfo=timezone.utc),
            end=datetime(2026, 11, 25, 19, 30, tzinfo=timezone.utc),
            label="Existing meeting",
        )
    ]
    slots = find_slots(
        now=NOW,
        timezone_name=TZ,
        duration_minutes=45,
        preferred_window=(window.start, window.end),
        busy=busy,
        limit=3,
    )
    assert slots
    assert all(slot.starts_at.astimezone(ZoneInfo(TZ)).strftime("%a") == "Wed" for slot in slots)
    assert all(slot.starts_at != busy[0].start for slot in slots)


def test_focus_block_downgrades_but_does_not_veto():
    window = parse_window("Can we meet Wednesday afternoon?", NOW, TZ)
    focus = BusyBlock(
        start=datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc),  # 13:00 NY
        end=datetime(2026, 11, 25, 20, 0, tzinfo=timezone.utc),  # 15:00 NY
        label="Deep work",
        kind="focus",
    )
    slots = find_slots(
        now=NOW,
        timezone_name=TZ,
        duration_minutes=45,
        preferred_window=(window.start, window.end),
        busy=[focus],
        limit=2,
    )
    assert slots, "a focus block must not remove every candidate"
    assert any("overlaps_focus_block" in slot.reasons for slot in slots)


def test_attendee_timezone_penalises_impossible_times():
    window = parse_window("Can we meet Wednesday afternoon?", NOW, TZ)
    without = find_slots(
        now=NOW,
        timezone_name=TZ,
        duration_minutes=45,
        preferred_window=(window.start, window.end),
        limit=1,
    )
    with_london = find_slots(
        now=NOW,
        timezone_name=TZ,
        duration_minutes=45,
        preferred_window=(window.start, window.end),
        attendee_timezones=["Europe/London"],
        limit=1,
    )
    assert without and with_london
    # 14:00 in New York is 19:00 in London; the engine must not choose it when a
    # London attendee is present.
    assert "outside_Europe/London_hours" not in without[0].reasons
    assert with_london[0].starts_at != without[0].starts_at


def test_format_dt_and_describe_slot_work_cross_platform():
    early = datetime(2026, 11, 5, 0, 5, tzinfo=timezone.utc)
    noon = datetime(2026, 11, 9, 12, 30, tzinfo=timezone.utc)
    assert format_dt(early, "%a %b %-d at %-I:%M %p") == "Thu Nov 5 at 12:05 AM"
    assert format_dt(noon, "%b %-d, %-I:%M %p") == "Nov 9, 12:30 PM"
    assert format_dt(early, "%%-d %-d") == "%-d 5"

    slot = Slot(
        starts_at=datetime(2026, 11, 25, 19, 0, tzinfo=timezone.utc),
        ends_at=datetime(2026, 11, 25, 19, 45, tzinfo=timezone.utc),
        score=1.0,
        timezone=TZ,
    )
    assert describe_slot(slot, TZ) == "Wed Nov 25, 2:00 PM"


def test_attention_and_overview_endpoint_succeed(db, user):
    now = datetime.now(timezone.utc)
    db.add(
        Meeting(
            user_id=user.id,
            title="Imminent sync",
            starts_at=now + timedelta(hours=2),
            ends_at=now + timedelta(hours=3),
            timezone=user.timezone,
            status=C.MEETING_SCHEDULED,
        )
    )
    db.add(
        Commitment(
            user_id=user.id,
            direction=C.COMMITMENT_USER_OWES,
            description="Send overdue summary",
            deadline=now - timedelta(hours=4),
            status="overdue",
            confidence=0.9,
        )
    )
    db.commit()

    items = attention(db, user, limit=10)
    kinds = {item.kind for item in items}
    assert {
        "commitment_at_risk",
        "task_blocked",
        "meeting_unprepared",
        "promise_due",
    }.issubset(kinds)

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        response = client.get("/api/overview")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["attention"]
    assert payload["stats"]["needs_attention"] == len(payload["attention"])


def test_day_month_abbreviations_and_ist_timezone_hint():
    now = datetime(2026, 11, 29, 18, 45, tzinfo=timezone.utc)  # Nov 30 00:15 IST
    analysis = heuristic.analyze(
        subject="Business Meeting",
        body=(
            "Please let me know your availability for a brief call or meeting "
            "on 1 December 2026 at 9PM IST."
        ),
        sender="sarvesh@example.com",
        now=now,
        timezone="America/New_York",
    )
    assert analysis.intent == "meeting_request"
    assert analysis.meeting is not None
    assert analysis.meeting.timezone_hint == "Asia/Kolkata"
    assert analysis.meeting.window is not None
    # 1 Dec 2026 9:00 PM IST (+05:30) == 1 Dec 2026 15:30 UTC
    assert analysis.meeting.window.start == datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)

    short_win = parse_window("Can we meet 1 dec 9pm?", now, "Asia/Kolkata")
    assert short_win is not None
    assert short_win.start == datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)

    # Even if outside 09:00-18:00 local working hours, explicit 9 PM slot is proposed for confirmation.
    slots = find_slots(
        now=now,
        timezone_name="Asia/Kolkata",
        working_hours_start="09:00",
        working_hours_end="18:00",
        duration_minutes=45,
        preferred_window=(short_win.start, short_win.end),
        limit=3,
    )
    assert slots
    assert slots[0].starts_at == datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)
    assert "outside_working_hours" in slots[0].reasons

