"""Integration health and fault injection (demo/testing)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.schemas import FaultInjection
from app.api.serializers import integration_out
from app.core import constants as C
from app.db.models import Integration, User
from app.db.session import get_db
from app.integrations.base import PROVIDER_CAPABILITIES
from app.integrations.mock import MockProviderState
from app.observability import audit

router = APIRouter(tags=["integrations"])


@router.get("/integrations")
def list_integrations(db: Session = Depends(get_db), user: User = Depends(current_user)):
    integrations = db.scalars(
        select(Integration).where(Integration.user_id == user.id).order_by(Integration.provider)
    )
    return {"integrations": [integration_out(integration) for integration in integrations]}


@router.post("/integrations/{provider}/reconnect")
def reconnect(provider: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if provider not in PROVIDER_CAPABILITIES:
        raise HTTPException(status_code=404, detail="unknown provider")
    integration = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id, Integration.provider == provider
        )
    )
    if integration is None:
        integration = Integration(
            user_id=user.id,
            provider=provider,
            status=C.INTEGRATION_CONNECTED,
            mode="mock",
            account_email=user.email,
            scopes=[],
        )
        db.add(integration)
    integration.status = C.INTEGRATION_CONNECTED
    integration.health_note = None
    integration.last_sync_at = datetime.now(timezone.utc)
    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        f"Reconnected {provider}",
        detail={"provider": provider},
        actor="user",
    )
    db.commit()
    return integration_out(integration)


@router.post("/integrations/faults")
def inject_fault(body: FaultInjection):
    """Inject a deterministic provider fault.

    `timeout_after_commit` is the important one: the provider applies the change
    and then loses the response, which is exactly the case a naive retry turns
    into a duplicate.
    """
    MockProviderState.inject_fault(
        body.provider, body.operation, body.mode, times=body.times
    )
    return {"injected": body.model_dump()}


@router.delete("/integrations/faults")
def clear_faults():
    MockProviderState.clear_all()
    return {"cleared": True}
