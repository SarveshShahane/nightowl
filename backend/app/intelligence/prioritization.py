"""Attention scoring.

"What needs my attention" is a product question with an engineering answer:
deterministic rules over structured records, ranked, each with its evidence and a
suggested next step. No model call is required to notice that a Friday deadline
depends on a dataset that never arrived.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.dates import format_dt, to_local
from app.db.models import Commitment, Memory, Meeting, Person, Project, Task, User


@dataclass
class AttentionItem:
    id: str
    kind: str
    severity: str  # critical | high | normal
    title: str
    detail: str
    evidence: list[str] = field(default_factory=list)
    suggested_action: str | None = None
    href: str | None = None
    score: float = 0.0

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "evidence": self.evidence,
            "suggested_action": self.suggested_action,
            "href": self.href,
            "score": round(self.score, 2),
        }


def deadline_risk(due_at: datetime | None, now: datetime | None = None, *, blocked: bool = False) -> str:
    if due_at is None:
        return "none"
    now = now or datetime.now(timezone.utc)
    if due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    remaining = due_at - now
    if remaining < timedelta(0):
        return "overdue"
    if blocked and remaining < timedelta(days=4):
        return "high"
    if remaining < timedelta(hours=36):
        return "high"
    if remaining < timedelta(days=3):
        return "medium"
    return "low"


def attention(db: Session, user: User, *, limit: int = 6) -> list[AttentionItem]:
    now = datetime.now(timezone.utc)
    items: list[AttentionItem] = []

    people = {p.id: p for p in db.scalars(select(Person).where(Person.user_id == user.id))}
    projects = {p.id: p for p in db.scalars(select(Project).where(Project.user_id == user.id))}
    tasks = list(db.scalars(select(Task).where(Task.user_id == user.id)))
    tasks_by_id = {t.id: t for t in tasks}

    # 1. Commitments owed to the user that are late or due soon.
    for commitment in db.scalars(
        select(Commitment).where(
            Commitment.user_id == user.id,
            Commitment.status.in_(["pending", "overdue"]),
        )
    ):
        risk = deadline_risk(commitment.deadline, now)
        if commitment.direction == C.COMMITMENT_OWED_TO_USER and risk in ("overdue", "high", "medium"):
            counterparty = people.get(commitment.counterparty_person_id or "")
            project = projects.get(commitment.project_id or "")
            severity = "critical" if risk == "overdue" else "high"
            items.append(
                AttentionItem(
                    id=commitment.id,
                    kind="commitment_at_risk",
                    severity=severity,
                    title=(
                        f"Waiting on {counterparty.name.split()[0] if counterparty else 'someone'}"
                        f": {commitment.description[:70]}"
                    ),
                    detail=(
                        f"{commitment.description} has not arrived. "
                        + (f"Your {project.name} deadline may be affected." if project else "")
                    ),
                    evidence=[
                        f"Commitment recorded {format_dt(to_local(commitment.created_at, user.timezone), '%b %-d')} (confidence {commitment.confidence:.0%})",
                        (
                            f"Deadline: {format_dt(to_local(commitment.deadline, user.timezone), '%a %b %-d')}"
                            if commitment.deadline
                            else "No explicit deadline"
                        ),
                    ],
                    suggested_action="Prepare a follow-up message",
                    href="/tasks",
                    score=95 if risk == "overdue" else 80,
                )
            )

    # 2. Blocked tasks with a deadline.
    for task in tasks:
        if task.status != C.TASK_BLOCKED and not task.blocked_by:
            continue
        if task.status in (C.TASK_DONE, C.TASK_CANCELLED):
            continue
        risk = deadline_risk(task.due_at, now, blocked=True)
        blockers = [tasks_by_id[bid].title for bid in (task.blocked_by or []) if bid in tasks_by_id]
        if risk in ("high", "overdue", "medium"):
            items.append(
                AttentionItem(
                    id=task.id,
                    kind="task_blocked",
                    severity="high" if risk in ("high", "overdue") else "normal",
                    title=f"Blocked: {task.title}",
                    detail=(
                        f"{task.title} is blocked"
                        + (f" by {blockers[0]}" if blockers else " by an unresolved dependency")
                        + (
                            f" and is due {format_dt(to_local(task.due_at, user.timezone), '%a %b %-d')}."
                            if task.due_at
                            else "."
                        )
                    ),
                    evidence=[f"Task status: {task.status}", f"Deadline risk: {risk}"],
                    suggested_action="Resolve the dependency or renegotiate the deadline",
                    href="/tasks",
                    score=88,
                )
            )

    # 3. Conflicting memories: never silently resolved.
    for memory in db.scalars(
        select(Memory).where(
            Memory.user_id == user.id, Memory.status == C.MEMORY_CONFLICTED
        )
    ):
        items.append(
            AttentionItem(
                id=memory.id,
                kind="memory_conflict",
                severity="normal",
                title=f"Conflicting information: {memory.subject}",
                detail=(
                    f"Two sources disagree about {memory.subject}. NightOwl kept both instead of "
                    "choosing one — confirm which is correct."
                ),
                evidence=[memory.content[:200]],
                suggested_action="Resolve the conflict in memory",
                href="/memory",
                score=55,
            )
        )

    # 4. Meetings in the next 18 hours without a briefing.
    soon = now + timedelta(hours=18)
    for meeting in db.scalars(
        select(Meeting).where(
            Meeting.user_id == user.id,
            Meeting.status == C.MEETING_SCHEDULED,
        )
    ):
        if not meeting.starts_at:
            continue
        starts = meeting.starts_at if meeting.starts_at.tzinfo else meeting.starts_at.replace(tzinfo=timezone.utc)
        if now <= starts <= soon and not meeting.briefing:
            local_starts = to_local(starts, user.timezone)
            items.append(
                AttentionItem(
                    id=meeting.id,
                    kind="meeting_unprepared",
                    severity="normal",
                    title=f"No briefing yet: {meeting.title}",
                    detail=f"{meeting.title} starts {format_dt(local_starts, '%a %b %-d at %-I:%M %p')}.",
                    evidence=["Meeting is within 18 hours", "No briefing recorded"],
                    suggested_action="Generate a briefing",
                    href="/calendar",
                    score=50,
                )
            )

    # 5. Overdue commitments the user owes other people.
    for commitment in db.scalars(
        select(Commitment).where(
            Commitment.user_id == user.id,
            Commitment.direction == C.COMMITMENT_USER_OWES,
            Commitment.status.in_(["pending", "overdue"]),
        )
    ):
        risk = deadline_risk(commitment.deadline, now)
        if risk in ("overdue", "high"):
            counterparty = people.get(commitment.counterparty_person_id or "")
            items.append(
                AttentionItem(
                    id=commitment.id,
                    kind="promise_due",
                    severity="high" if risk == "overdue" else "normal",
                    title=f"You promised: {commitment.description[:70]}",
                    detail=(
                        f"Promised to {counterparty.name if counterparty else 'a colleague'}"
                        + (
                            f" by {format_dt(to_local(commitment.deadline, user.timezone), '%a %b %-d')}."
                            if commitment.deadline
                            else "."
                        )
                    ),
                    evidence=[f"Confidence {commitment.confidence:.0%}", f"Status: {commitment.status}"],
                    suggested_action="Send it, or send a revised timeline",
                    href="/tasks",
                    score=78 if risk == "overdue" else 60,
                )
            )

    items.sort(key=lambda item: -item.score)
    return items[:limit]
