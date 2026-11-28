"""Context reconstruction.

Turns a raw event into a situated one: who sent it, which conversation it belongs
to, which project it is about, and what the user already knows. This is the layer
that makes "what's happening with the project?" answerable across platforms.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.db.models import (
    Conversation,
    Event,
    Meeting,
    Message,
    Person,
    Project,
    Task,
    User,
)
from app.intelligence.scheduling import BusyBlock


# --------------------------------------------------------------------------
# entities
# --------------------------------------------------------------------------
def resolve_person(db: Session, user: User, *, email: str | None, name: str | None = None, timezone_name: str | None = None) -> Person | None:
    if not email and not name:
        return None

    if email:
        for person in db.scalars(select(Person).where(Person.user_id == user.id)):
            if email.lower() in [e.lower() for e in (person.emails or [])]:
                return person

    if name:
        match = db.scalar(
            select(Person).where(Person.user_id == user.id, Person.name == name)
        )
        if match:
            return match

    if not email:
        return None

    domain = email.split("@")[-1]
    person = Person(
        user_id=user.id,
        name=name or email.split("@")[0].replace(".", " ").title(),
        emails=[email.lower()],
        handles={},
        org=domain.split(".")[0].title(),
        relationship="external" if domain not in _internal_domains(user) else "colleague",
        timezone=timezone_name or user.timezone,
    )
    db.add(person)
    db.flush()
    return person


def resolve_project(db: Session, user: User, *, text: str, hint: str | None = None) -> Project | None:
    projects = list(db.scalars(select(Project).where(Project.user_id == user.id)))
    if not projects:
        return None

    lowered = text.lower()
    if hint:
        for project in projects:
            if project.name.lower() == hint.lower():
                return project

    # Name match, then keyword match against the description.
    for project in projects:
        if project.name.lower() in lowered:
            return project

    best: tuple[float, Project] | None = None
    for project in projects:
        keywords = [
            word
            for word in (project.description or "").lower().replace(",", " ").split()
            if len(word) > 4
        ]
        if not keywords:
            continue
        hits = sum(1 for word in keywords if word in lowered)
        score = hits / len(keywords)
        if hits >= 2 and score >= 0.2 and (best is None or score > best[0]):
            best = (score, project)
    return best[1] if best else None


def resolve_conversation(
    db: Session,
    user: User,
    *,
    event: Event,
    person: Person | None,
    project: Project | None,
    subject: str | None,
) -> Conversation:
    thread_key = (event.payload or {}).get("thread_key")
    conversations = list(db.scalars(select(Conversation).where(Conversation.user_id == user.id)))

    if thread_key:
        for conversation in conversations:
            if thread_key in (conversation.participant_ids or []):
                continue
            if conversation.summary and thread_key in conversation.summary:
                return conversation

    if subject:
        base = _normalise_subject(subject)
        for conversation in conversations:
            if _normalise_subject(conversation.subject) == base:
                if person is None or person.id in (conversation.participant_ids or []):
                    if person and person.id not in conversation.participant_ids:
                        conversation.participant_ids = list(conversation.participant_ids or []) + [person.id]
                    return conversation

    conversation = Conversation(
        user_id=user.id,
        subject=subject or "Untitled conversation",
        project_id=project.id if project else None,
        state=C.CONVERSATION_PENDING,
        participant_ids=[person.id] if person else [],
        sources=[event.source],
    )
    db.add(conversation)
    db.flush()
    return conversation


def _normalise_subject(subject: str) -> str:
    lowered = subject.lower().strip()
    for prefix in ("re:", "fwd:", "fw:"):
        while lowered.startswith(prefix):
            lowered = lowered[len(prefix) :].strip()
    return lowered


def _internal_domains(user: User) -> list[str]:
    policies = user.policies or {}
    return [str(domain).lower() for domain in policies.get("internal_domains", [])]


# --------------------------------------------------------------------------
# availability
# --------------------------------------------------------------------------
def busy_blocks(db: Session, user: User, *, horizon_days: int = 10) -> list[BusyBlock]:
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=horizon_days)
    blocks: list[BusyBlock] = []

    meetings = db.scalars(
        select(Meeting).where(
            Meeting.user_id == user.id,
            Meeting.status == C.MEETING_SCHEDULED,
            Meeting.starts_at != None,  # noqa: E711
        )
    )
    for meeting in meetings:
        if not meeting.starts_at or not meeting.ends_at:
            continue
        starts = _ensure_utc(meeting.starts_at)
        ends = _ensure_utc(meeting.ends_at)
        if ends < now or starts > horizon:
            continue
        blocks.append(BusyBlock(starts, ends, meeting.title, "meeting"))

    focus = (user.policies or {}).get("focus_blocks", [])
    for entry in focus:
        block = _focus_block(entry, now, horizon_days, user.timezone)
        if block:
            blocks.append(block)

    return blocks


def _focus_block(
    entry: dict[str, Any], now: datetime, horizon_days: int, timezone_name: str = "UTC"
) -> BusyBlock | None:
    try:
        weekday = int(entry.get("weekday", 2))
        start_hour, start_minute = [int(v) for v in str(entry.get("start", "13:00")).split(":")]
        end_hour, end_minute = [int(v) for v in str(entry.get("end", "15:00")).split(":")]
    except (ValueError, TypeError):
        return None

    # Focus blocks are expressed in the user's local time, then stored in UTC.
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = ZoneInfo("UTC")

    start = now.astimezone(tz)
    for offset in range(horizon_days + 1):
        day = (start + timedelta(days=offset)).date()
        if day.weekday() != weekday:
            continue
        block_start = datetime(
            day.year, day.month, day.day, start_hour, start_minute, tzinfo=tz
        ).astimezone(timezone.utc)
        block_end = datetime(
            day.year, day.month, day.day, end_hour, end_minute, tzinfo=tz
        ).astimezone(timezone.utc)
        if block_start <= now:
            continue
        return BusyBlock(block_start, block_end, entry.get("label", "Focus time"), "focus")
    return None


def _ensure_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# project context
# --------------------------------------------------------------------------
def project_context(db: Session, user: User, project: Project | None) -> dict[str, Any]:
    if not project:
        return {"project": None, "tasks": [], "meetings": [], "commitments": [], "decisions": []}

    tasks = list(
        db.scalars(
            select(Task).where(
                Task.user_id == user.id,
                Task.project_id == project.id,
                Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
            )
        )
    )
    meetings = list(
        db.scalars(
            select(Meeting).where(
                Meeting.user_id == user.id,
                Meeting.project_id == project.id,
                Meeting.status == C.MEETING_SCHEDULED,
            )
        )
    )
    from app.db.models import Commitment, Decision

    commitments = list(
        db.scalars(
            select(Commitment).where(
                Commitment.user_id == user.id,
                Commitment.project_id == project.id,
                Commitment.status.in_(["pending", "overdue"]),
            )
        )
    )
    decisions = list(
        db.scalars(select(Decision).where(Decision.user_id == user.id, Decision.project_id == project.id))
    )
    return {
        "project": project,
        "tasks": tasks,
        "meetings": meetings,
        "commitments": commitments,
        "decisions": decisions,
    }
