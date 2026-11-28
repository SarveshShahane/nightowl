"""Append-only audit log.

The audit trail answers the only question that matters for trust: *why did it do
that?* Rows are never updated or deleted by application code, including by the
kill switch.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core import constants as C
from app.db.models import AuditLog


def record(
    db: Session,
    user_id: str,
    category: str,
    summary: str,
    *,
    detail: dict[str, Any] | None = None,
    actor: str = "agent",
    workflow_id: str | None = None,
    action_id: str | None = None,
    severity: str = "info",
) -> AuditLog:
    entry = AuditLog(
        user_id=user_id,
        category=category,
        summary=summary[:400],
        detail=detail or {},
        actor=actor,
        workflow_id=workflow_id,
        action_id=action_id,
        severity=severity,
    )
    db.add(entry)
    db.flush()
    return entry


def log_policy_block(db: Session, user_id: str, reason: str, **detail: Any) -> None:
    record(
        db,
        user_id,
        C.AUDIT_POLICY,
        f"Policy blocked an action: {reason}",
        detail=detail,
        severity="warning",
    )


def log_security_block(db: Session, user_id: str, summary: str, **detail: Any) -> None:
    record(
        db,
        user_id,
        C.AUDIT_SECURITY,
        summary,
        detail=detail,
        severity="critical",
    )
