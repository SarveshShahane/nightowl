"""Daily executive digest generator for Track 1 Inbox & Calendar."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.dates import format_dt, safe_tz, to_local
from app.db.models import Approval, Commitment, Conversation, Meeting, Person, Task, User


def generate_daily_digest(db: Session, user: User, *, now: datetime | None = None) -> dict[str, Any]:
    """Build a structured morning brief of meetings, commitments, tasks, approvals, and inbox."""
    utc_now = now or datetime.now(timezone.utc)
    if utc_now.tzinfo is None:
        utc_now = utc_now.replace(tzinfo=timezone.utc)

    tz = safe_tz(user.timezone)
    local_now = utc_now.astimezone(tz)
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    day_end = day_start + timedelta(days=1)
    soon_cutoff = utc_now + timedelta(hours=48)

    people_by_id = {
        p.id: p.name
        for p in db.scalars(select(Person).where(Person.user_id == user.id))
    }

    meetings_today: list[dict[str, Any]] = []
    for m in db.scalars(
        select(Meeting)
        .where(
            Meeting.user_id == user.id,
            Meeting.status == C.MEETING_SCHEDULED,
            Meeting.starts_at != None,  # noqa: E711
            Meeting.starts_at >= day_start,
            Meeting.starts_at < day_end,
        )
        .order_by(Meeting.starts_at.asc())
    ):
        local_start = to_local(m.starts_at, user.timezone)
        meetings_today.append(
            {
                "id": m.id,
                "title": m.title,
                "starts_at": m.starts_at.isoformat() if m.starts_at else None,
                "when_local": format_dt(local_start, "%-I:%M %p") if local_start else "",
                "attendees": [people_by_id.get(pid, pid) for pid in (m.attendee_person_ids or [])],
            }
        )

    overdue_commitments: list[dict[str, Any]] = []
    due_soon_commitments: list[dict[str, Any]] = []
    for c in db.scalars(
        select(Commitment)
        .where(
            Commitment.user_id == user.id,
            Commitment.status.in_(["pending", "overdue"]),
        )
        .order_by(Commitment.deadline.asc())
    ):
        item = {
            "id": c.id,
            "description": c.description,
            "direction": c.direction,
            "status": c.status,
            "deadline": c.deadline.isoformat() if c.deadline else None,
            "counterparty": people_by_id.get(c.counterparty_person_id or "", "Contact"),
        }
        if c.status == "overdue" or (c.deadline and (c.deadline.replace(tzinfo=timezone.utc) if c.deadline.tzinfo is None else c.deadline) < utc_now):
            overdue_commitments.append(item)
        elif c.deadline and (c.deadline.replace(tzinfo=timezone.utc) if c.deadline.tzinfo is None else c.deadline) <= soon_cutoff:
            due_soon_commitments.append(item)

    priority_tasks = [
        {
            "id": t.id,
            "title": t.title,
            "priority": t.priority,
            "status": t.status,
            "due_at": t.due_at.isoformat() if t.due_at else None,
        }
        for t in db.scalars(
            select(Task)
            .where(
                Task.user_id == user.id,
                Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
            )
            .order_by(Task.priority.desc(), Task.due_at.asc())
            .limit(6)
        )
    ]

    pending_approvals = int(
        db.scalar(
            select(func.count(Approval.id)).where(
                Approval.user_id == user.id,
                Approval.decision.is_(None),
            )
        )
        or 0
    )

    awaiting_conversations = [
        {
            "id": conv.id,
            "subject": conv.subject,
            "open_question": conv.open_question,
        }
        for conv in db.scalars(
            select(Conversation)
            .where(
                Conversation.user_id == user.id,
                Conversation.state == C.CONVERSATION_AWAITING_USER,
            )
            .order_by(Conversation.last_activity_at.desc())
            .limit(5)
        )
    ]

    lines = [
        f"Daily Digest for {format_dt(local_now, '%A, %B %-d')}",
        f"- Meetings today: {len(meetings_today)}",
        f"- Commitments overdue: {len(overdue_commitments)} | due within 48h: {len(due_soon_commitments)}",
        f"- Priority tasks open: {len(priority_tasks)}",
        f"- Pending approvals: {pending_approvals}",
        f"- Threads awaiting response: {len(awaiting_conversations)}",
    ]

    return {
        "generated_at": utc_now.isoformat(),
        "date_local": local_now.date().isoformat(),
        "timezone": user.timezone,
        "meetings_today": meetings_today,
        "overdue_commitments": overdue_commitments,
        "due_soon_commitments": due_soon_commitments,
        "priority_tasks": priority_tasks,
        "pending_approvals": pending_approvals,
        "awaiting_conversations": awaiting_conversations,
        "summary": "\n".join(lines),
    }
