"""Control plane: approvals, policies and the kill switch.

Everything here is an explicit human decision, recorded as such in the audit log.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, execution_engine
from app.api.schemas import ApprovalDecision, KillSwitchRequest, PolicyUpdate
from app.api.serializers import action_out, approval_out, user_out, workflow_out
from app.core import constants as C
from app.core.control import kill_switch_active, set_kill_switch
from app.db.models import Action, Approval, User, Workflow
from app.db.session import get_db
from app.execution.engine import ExecutionEngine
from app.observability import audit
from app.workflows.registry import get_runtime

router = APIRouter(tags=["control"])


@router.get("/approvals")
def list_approvals(db: Session = Depends(get_db), user: User = Depends(current_user)):
    pending = []
    for approval in db.scalars(
        select(Approval)
        .where(Approval.user_id == user.id, Approval.decision.is_(None))
        .order_by(Approval.requested_at)
    ):
        pending.append(approval_out(approval, db.get(Action, approval.action_id)))

    decided = [
        approval_out(approval, db.get(Action, approval.action_id))
        for approval in db.scalars(
            select(Approval)
            .where(Approval.user_id == user.id, Approval.decision.isnot(None))
            .order_by(Approval.decided_at.desc())
            .limit(10)
        )
    ]
    return {"pending": pending, "recent": decided}


@router.post("/approvals/{approval_id}/decide")
def decide_approval(
    approval_id: str,
    body: ApprovalDecision,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    engine: ExecutionEngine = Depends(execution_engine),
):
    approval = db.get(Approval, approval_id)
    if not approval or approval.user_id != user.id:
        raise HTTPException(status_code=404, detail="approval not found")
    if approval.decision:
        raise HTTPException(status_code=409, detail="approval already decided")
    if kill_switch_active(user) and body.approved:
        raise HTTPException(
            status_code=409,
            detail="Kill switch is active. Deactivate it before approving actions.",
        )

    action = engine.decide(
        approval_id, approved=body.approved, decided_by="user", note=body.note
    )
    workflow = db.get(Workflow, action.workflow_id) if action.workflow_id else None

    if body.approved:
        action = engine.execute(action)
        db.commit()
        if workflow:
            workflow = get_runtime().run(db, workflow, user)
    else:
        if workflow and workflow.status in (
            C.WORKFLOW_AWAITING_APPROVAL,
            C.WORKFLOW_RUNNING,
        ):
            workflow.status = C.WORKFLOW_CANCELLED
            workflow.error = "approval rejected by user"
            audit.record(
                db,
                user.id,
                C.AUDIT_POLICY,
                "Workflow cancelled after approval was rejected",
                detail={"workflow_id": workflow.id},
                workflow_id=workflow.id,
                severity="warning",
            )
        db.commit()

    db.refresh(approval)
    return {
        "approval": approval_out(approval, action),
        "action": action_out(action),
        "workflow": workflow_out(workflow) if workflow else None,
    }


@router.get("/policies")
def get_policies(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {
        "user": user_out(user),
        "kill_switch": kill_switch_active(user),
        "effective": {
            "autonomy_ceiling": __import__("app.core.config.settings", fromlist=["settings"]).settings.autonomy_ceiling,
            "require_approval_for_high_risk": __import__(
                "app.core.config.settings", fromlist=["settings"]
            ).settings.require_approval_for_high_risk,
        },
    }


@router.put("/policies")
def update_policies(
    body: PolicyUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    policies = dict(user.policies or {})
    incoming = dict(body.policies or {})
    # The kill switch is controlled through its own endpoint so it can never be
    # flipped as a side effect of saving preferences.
    incoming.pop("kill_switch", None)
    policies.update(incoming)
    user.policies = policies
    audit.record(
        db,
        user.id,
        C.AUDIT_POLICY,
        "User updated autonomy policies",
        detail={"keys": list(incoming.keys())},
        actor="user",
    )
    db.commit()
    return user_out(user)


@router.post("/control/kill-switch")
def kill_switch(
    body: KillSwitchRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    set_kill_switch(user, body.active)

    cancelled_actions = 0
    cancelled_workflows = 0
    if body.active:
        for action in db.scalars(
            select(Action).where(
                Action.user_id == user.id,
                Action.state.notin_(list(C.TERMINAL_ACTION_STATES)),
            )
        ):
            action.state = C.ACTION_CANCELLED
            action.error = "kill switch active"
            cancelled_actions += 1
        for workflow in db.scalars(
            select(Workflow).where(
                Workflow.user_id == user.id,
                Workflow.status.in_([C.WORKFLOW_RUNNING, C.WORKFLOW_WAITING]),
            )
        ):
            workflow.status = C.WORKFLOW_CANCELLED
            workflow.error = "kill switch active"
            cancelled_workflows += 1

    audit.record(
        db,
        user.id,
        C.AUDIT_SECURITY,
        f"Kill switch {'activated' if body.active else 'released'}",
        detail={
            "reason": body.reason,
            "cancelled_actions": cancelled_actions,
            "cancelled_workflows": cancelled_workflows,
        },
        actor="user",
        severity="critical" if body.active else "warning",
    )
    db.commit()
    return {
        "active": body.active,
        "cancelled_actions": cancelled_actions,
        "cancelled_workflows": cancelled_workflows,
        "user": user_out(user),
    }
