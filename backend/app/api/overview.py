"""Overview: what happened, what matters, what needs you."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.serializers import (
    Lookups,
    audit_out,
    commitment_out,
    dt,
    integration_out,
    meeting_out,
    workflow_out,
)
from app.core import constants as C
from app.core.control import kill_switch_active
from app.core.dates import to_local
from app.db.models import (
    Action,
    Approval,
    AuditLog,
    Commitment,
    Event,
    Integration,
    Meeting,
    Message,
    Task,
    User,
    Workflow,
)
from app.db.session import get_db
from app.intelligence.prioritization import attention
from app.workflows.daily_digest import generate_daily_digest

router = APIRouter(tags=["overview"])


def _greeting(hour: int) -> str:
    if hour < 5:
        return "Still up?"
    if hour < 12:
        return "Good morning"
    if hour < 18:
        return "Good afternoon"
    return "Good evening"


@router.get("/overview")
def overview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    lookups = Lookups(db, user)
    now = datetime.now(timezone.utc)
    since = now - timedelta(hours=24)

    messages_processed = db.scalar(
        select(func.count(Event.id)).where(
            Event.user_id == user.id,
            Event.processing_status.in_(["processed", "ignored"]),
        )
    ) or 0

    meetings_scheduled = db.scalar(
        select(func.count(Meeting.id)).where(
            Meeting.user_id == user.id, Meeting.status == C.MEETING_SCHEDULED
        )
    ) or 0

    tasks_identified = db.scalar(
        select(func.count(Task.id)).where(
            Task.user_id == user.id,
            Task.source_kind.in_(["message", "agent", "workflow", "commitment"]),
        )
    ) or 0

    pending_commitments = db.scalar(
        select(func.count(Commitment.id)).where(
            Commitment.user_id == user.id, Commitment.status.in_(["pending", "overdue"])
        )
    ) or 0

    attention_items = attention(db, user, limit=4)
    controls = {
        "autonomous_execution": not kill_switch_active(user, db),
        "kill_switch": kill_switch_active(user, db),
        "pending_approvals": db.scalar(
            select(func.count(Approval.id)).where(
                Approval.user_id == user.id, Approval.decision.is_(None)
            )
        )
        or 0,
        "connected_integrations": db.scalar(
            select(func.count(Integration.id)).where(
                Integration.user_id == user.id,
                Integration.status == C.INTEGRATION_CONNECTED,
            )
        )
        or 0,
    }

    recent_activity = [
        audit_out(entry)
        for entry in db.scalars(
            select(AuditLog)
            .where(AuditLog.user_id == user.id)
            .order_by(AuditLog.at.desc())
            .limit(8)
        )
    ]

    upcoming = [
        meeting_out(meeting, lookups)
        for meeting in db.scalars(
            select(Meeting)
            .where(
                Meeting.user_id == user.id,
                Meeting.status == C.MEETING_SCHEDULED,
                Meeting.starts_at >= now - timedelta(hours=1),
            )
            .order_by(Meeting.starts_at)
            .limit(3)
        )
    ]

    due_commitments = [
        commitment_out(commitment, lookups)
        for commitment in db.scalars(
            select(Commitment)
            .where(
                Commitment.user_id == user.id,
                Commitment.status.in_(["pending", "overdue"]),
            )
            .order_by(Commitment.deadline)
            .limit(4)
        )
    ]

    running_workflows = [
        workflow_out(workflow)
        for workflow in db.scalars(
            select(Workflow)
            .where(
                Workflow.user_id == user.id,
                Workflow.status.in_(
                    [C.WORKFLOW_RUNNING, C.WORKFLOW_AWAITING_APPROVAL, C.WORKFLOW_WAITING]
                ),
            )
            .order_by(Workflow.updated_at.desc())
            .limit(3)
        )
    ]

    local_hour = to_local(now, user.timezone).hour

    return {
        "greeting": _greeting(local_hour),
        "name": user.name.split()[0],
        "generated_at": dt(now),
        "window": {"since": dt(since), "until": dt(now)},
        "stats": {
            "messages_processed": messages_processed,
            "meetings_scheduled": meetings_scheduled,
            "tasks_identified": tasks_identified,
            "pending_commitments": pending_commitments,
            "needs_attention": len(attention_items),
        },
        "attention": [item.as_dict() for item in attention_items],
        "recent_activity": recent_activity,
        "upcoming_meetings": upcoming,
        "commitments": due_commitments,
        "workflows": running_workflows,
        "controls": controls,
    }


@router.get("/stats/autonomy")
def autonomy_stats(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Action outcomes — the numbers that decide whether autonomy is earned."""
    rows = db.scalars(select(Action).where(Action.user_id == user.id))
    total = 0
    succeeded = 0
    escalated = 0
    failed = 0
    pending = 0
    autonomy_counts: dict[str, int] = {}
    for action in rows:
        total += 1
        if action.state == C.ACTION_SUCCEEDED:
            succeeded += 1
        elif action.state == C.ACTION_ESCALATED:
            escalated += 1
        elif action.state == C.ACTION_FAILED:
            failed += 1
        elif action.state in (C.ACTION_AWAITING_APPROVAL, C.ACTION_PROPOSED):
            pending += 1
        autonomy_counts[action.autonomy] = autonomy_counts.get(action.autonomy, 0) + 1

    return {
        "total_actions": total,
        "succeeded": succeeded,
        "escalated": escalated,
        "failed": failed,
        "awaiting_decision": pending,
        "by_autonomy": autonomy_counts,
        "success_rate": round(succeeded / total, 3) if total else None,
    }


@router.get("/overview/digest")
def daily_digest(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Daily executive brief of today's meetings, deadlines, tasks, approvals, and inbox."""
    return generate_daily_digest(db, user)
