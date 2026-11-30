"""Tasks, commitments and decisions."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.schemas import CommitmentUpdate, TaskUpdate
from app.api.serializers import Lookups, commitment_out, decision_out, dt, task_out
from app.core import constants as C
from app.core.control import kill_switch_active
from app.core.security.isolation import assert_owner
from app.db.models import Commitment, Decision, Task, User
from app.db.session import get_db
from app.intelligence.prioritization import deadline_risk
from app.workflows.registry import FOLLOWUP_NUDGE, get_runtime

router = APIRouter(tags=["work"])


@router.get("/tasks")
def list_tasks(db: Session = Depends(get_db), user: User = Depends(current_user)):
    lookups = Lookups(db, user)
    now = datetime.now(timezone.utc)
    tasks = []
    for task in db.scalars(
        select(Task).where(Task.user_id == user.id).order_by(Task.due_at, Task.created_at)
    ):
        payload = task_out(task, lookups)
        payload["risk"] = deadline_risk(task.due_at, now, blocked=bool(task.blocked_by))
        payload["blocked_by_titles"] = [
            blocked.title
            for blocked in db.scalars(select(Task).where(Task.id.in_(task.blocked_by or [])))
        ]
        tasks.append(payload)
    return {"tasks": tasks, "count": len(tasks)}


@router.patch("/tasks/{task_id}")
def update_task(
    task_id: str,
    body: TaskUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    task = assert_owner(db.get(Task, task_id), user.id, what="task")
    if body.status:
        task.status = body.status
        if body.status == C.TASK_DONE:
            for commitment in db.scalars(
                select(Commitment).where(Commitment.id == task.commitment_id)
            ):
                commitment.status = "fulfilled"
    if body.priority:
        task.priority = body.priority
    db.commit()
    return task_out(task, Lookups(db, user))


@router.get("/commitments")
def list_commitments(db: Session = Depends(get_db), user: User = Depends(current_user)):
    lookups = Lookups(db, user)
    now = datetime.now(timezone.utc)
    items = []
    for commitment in db.scalars(
        select(Commitment)
        .where(Commitment.user_id == user.id)
        .order_by(Commitment.deadline, Commitment.created_at)
    ):
        payload = commitment_out(commitment, lookups)
        payload["risk"] = deadline_risk(commitment.deadline, now)
        items.append(payload)

    owed_to_user = [item for item in items if item["direction"] == C.COMMITMENT_OWED_TO_USER]
    owed_by_user = [item for item in items if item["direction"] == C.COMMITMENT_USER_OWES]
    return {"commitments": items, "owed_to_you": owed_to_user, "owed_by_you": owed_by_user}


@router.patch("/commitments/{commitment_id}")
def update_commitment(
    commitment_id: str,
    body: CommitmentUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    commitment = assert_owner(db.get(Commitment, commitment_id), user.id, what="commitment")
    if body.status not in C.COMMITMENT_STATUS:
        raise HTTPException(status_code=422, detail="invalid commitment status")
    commitment.status = body.status
    commitment.updated_at = datetime.now(timezone.utc)
    db.commit()
    return commitment_out(commitment, Lookups(db, user))


@router.post("/commitments/{commitment_id}/follow-up")
def trigger_commitment_followup(
    commitment_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Trigger an immediate follow-up nudge workflow for an owed commitment."""
    commitment = assert_owner(db.get(Commitment, commitment_id), user.id, what="commitment")
    if kill_switch_active(user, db):
        raise HTTPException(
            status_code=409,
            detail="Kill switch is active; follow-up nudges are paused",
        )
    if commitment.direction != C.COMMITMENT_OWED_TO_USER:
        raise HTTPException(
            status_code=422,
            detail="Follow-up nudges apply only to commitments owed to you",
        )
    if commitment.status not in ("pending", "overdue"):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot follow up on a {commitment.status} commitment",
        )

    runtime = get_runtime()
    workflow = runtime.start(
        db,
        user,
        kind=FOLLOWUP_NUDGE,
        event=None,
        seed={"commitment_id": commitment.id, "manual": True},
        correlation_id=f"nudge:{commitment.id}",
    )
    workflow = runtime.run(db, workflow, user)
    db.commit()
    db.refresh(commitment)
    return {
        "workflow_id": workflow.id,
        "workflow_status": workflow.status,
        "commitment": commitment_out(commitment, Lookups(db, user)),
    }


@router.get("/decisions")
def list_decisions(db: Session = Depends(get_db), user: User = Depends(current_user)):
    lookups = Lookups(db, user)
    return {
        "decisions": [
            decision_out(decision, lookups)
            for decision in db.scalars(
                select(Decision)
                .where(Decision.user_id == user.id)
                .order_by(Decision.created_at.desc())
            )
        ]
    }
