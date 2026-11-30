"""Workflow control: inspect state and resume after approvals or restarts."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.serializers import workflow_out
from app.core import constants as C
from app.core.control import kill_switch_active
from app.core.security.isolation import assert_owner
from app.db.models import User, Workflow
from app.db.session import get_db
from app.workflows.registry import get_runtime

router = APIRouter(tags=["workflows"])


@router.post("/workflows/{workflow_id}/run")
def resume_workflow(
    workflow_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)
):
    workflow = assert_owner(db.get(Workflow, workflow_id), user.id, what="workflow")
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="kill switch is active")
    if workflow.status in (C.WORKFLOW_COMPLETED, C.WORKFLOW_CANCELLED):
        raise HTTPException(status_code=409, detail=f"workflow is {workflow.status}")

    workflow = get_runtime().run(db, workflow, user)
    db.commit()
    return workflow_out(workflow)
