"""Shared helpers for Track 1 workflows."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.dates import format_dt, safe_tz
from app.db.models import Action, Approval, Event, Person
from app.workflows.runtime import (
    STEP_BLOCKED,
    STEP_CONTINUE,
    STEP_FAILED,
    StepContext,
    StepOutcome,
)


def ensure_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def human_when(iso_value: str | None, timezone_name: str) -> str:
    """Format an ISO timestamp safely across platforms in the user's timezone."""
    if not iso_value:
        return "the proposed time"
    try:
        tz = safe_tz(timezone_name)
        value = ensure_utc(datetime.fromisoformat(iso_value)).astimezone(tz)
        return format_dt(value, "%A, %B %-d at %-I:%M %p")
    except Exception:
        return iso_value


def approval_for_action(ctx: StepContext, action_id: str) -> Approval | None:
    return ctx.db.scalar(
        select(Approval).where(
            Approval.user_id == ctx.user.id,
            Approval.action_id == action_id,
            Approval.decision.is_(None),
        )
    )


def attendee_timezones(ctx: StepContext, person: Person | None) -> list[str]:
    zones: list[str] = []
    if person and person.timezone and person.timezone != ctx.user.timezone:
        zones.append(person.timezone)
    hint = ((ctx.data.get("analysis") or {}).get("meeting") or {}).get("timezone_hint")
    if hint and hint != ctx.user.timezone and hint not in zones:
        zones.append(hint)
    return zones


def collect_attendees(
    db: Session,
    person_ids: list[str] | None,
    extra_person_id: str | None = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """Build deduplicated attendee dicts and primary recipient emails."""
    ordered_ids: list[str] = []
    for pid in list(person_ids or []) + ([extra_person_id] if extra_person_id else []):
        if pid and pid not in ordered_ids:
            ordered_ids.append(pid)

    attendees: list[dict[str, str]] = []
    emails: list[str] = []
    for pid in ordered_ids:
        person = db.get(Person, pid)
        if not person:
            continue
        email = (person.emails or [None])[0]
        entry = {"person_id": person.id, "name": person.name}
        if email:
            entry["email"] = email
            if email not in emails:
                emails.append(email)
        attendees.append(entry)
    return attendees, emails


def slack_reply_target_from_event(
    event: Event | None,
    thread_key: str | None = None,
) -> dict[str, Any] | None:
    """Extract normalized Slack reply target metadata from an inbound Slack event."""
    if not event or event.source != "slack":
        return None
    raw = (event.payload or {}).get("raw") or {}
    channel = (
        raw.get("channel_id")
        or raw.get("channel")
        or raw.get("slack_user_id")
    )
    if not channel and thread_key and str(thread_key).startswith("slack:"):
        parts = str(thread_key).split(":")
        if len(parts) >= 2 and parts[1]:
            channel = parts[1]
    if not channel:
        return None
    payload: dict[str, Any] = {"channel": str(channel)}
    thread_ts = raw.get("root_ts") or raw.get("raw_ts") or thread_key
    if thread_ts:
        payload["thread_ts"] = thread_ts
    if raw.get("slack_user_id"):
        payload["slack_user_id"] = str(raw["slack_user_id"])
    if raw.get("via_bot") is not None:
        payload["via_bot"] = bool(raw["via_bot"])
    return payload


def gate_action(
    ctx: StepContext,
    action: Action,
    *,
    id_key: str,
    extra_updates: dict[str, Any] | None = None,
    fail_on_reject: bool = True,
    reject_note: str = "denied by policy",
) -> tuple[Action | None, StepOutcome | None]:
    """Advance an action through approval, execution, or rejection consistently."""
    updates: dict[str, Any] = {id_key: action.id, **(extra_updates or {})}

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = approval_for_action(ctx, action.id)
        return None, StepOutcome(
            STEP_BLOCKED,
            updates=updates,
            note=f"{action.kind} waiting for approval",
            approval_id=approval.id if approval else None,
        )

    if action.state == C.ACTION_REJECTED:
        if fail_on_reject:
            return None, StepOutcome(
                STEP_FAILED,
                updates=updates,
                error=action.error or "action_rejected",
                note=reject_note,
            )
        return action, StepOutcome(STEP_CONTINUE, updates=updates, note=reject_note)

    if action.state != C.ACTION_SUCCEEDED:
        action = ctx.engine.execute(action)

    return action, None
