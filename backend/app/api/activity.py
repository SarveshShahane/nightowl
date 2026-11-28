"""Activity, actions and workflow introspection."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.serializers import action_out, audit_out, workflow_out
from app.core.security.isolation import assert_owner
from app.db.models import Action, AuditLog, User, Workflow
from app.db.session import get_db

router = APIRouter(tags=["activity"])


@router.get("/activity")
def list_activity(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    category: str | None = Query(default=None),
    limit: int = Query(default=60, le=300),
):
    stmt = select(AuditLog).where(AuditLog.user_id == user.id)
    if category:
        stmt = stmt.where(AuditLog.category == category)
    entries = db.scalars(stmt.order_by(AuditLog.at.desc()).limit(limit))
    return {"activity": [audit_out(entry) for entry in entries]}


@router.get("/actions")
def list_actions(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    limit: int = Query(default=50, le=200),
):
    actions = db.scalars(
        select(Action).where(Action.user_id == user.id).order_by(Action.proposed_at.desc()).limit(limit)
    )
    return {"actions": [action_out(action) for action in actions]}


@router.get("/actions/{action_id}")
def get_action(action_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    action = assert_owner(db.get(Action, action_id), user.id, what="action")
    return action_out(action)


@router.get("/workflows")
def list_workflows(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    limit: int = Query(default=30, le=100),
):
    workflows = db.scalars(
        select(Workflow)
        .where(Workflow.user_id == user.id)
        .order_by(Workflow.updated_at.desc())
        .limit(limit)
    )
    return {"workflows": [workflow_out(workflow) for workflow in workflows]}


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    workflow = assert_owner(db.get(Workflow, workflow_id), user.id, what="workflow")
    return workflow_out(workflow)
