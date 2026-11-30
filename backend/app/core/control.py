"""Global control state (kill switch) and real-time cancellation propagation.

The kill switch is durable on the user's policy record and propagates across
both separate worker processes (fresh DB reads) and in-flight calls within the
current process (CancellationRegistry). Only an explicit user action clears it.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.config.settings import settings
from app.db.models import Action, Approval, User, Workflow
from app.observability import audit

KILL_SWITCH_KEY = "kill_switch"
KILL_SWITCH_REASON_KEY = "kill_switch_reason"
KILL_SWITCH_AT_KEY = "kill_switch_at"
CIRCUIT_BREAKER_RESET_KEY = "circuit_breaker_reset_at"


class CancellationRegistry:
    """Thread-safe in-process cancellation signals keyed by user_id."""

    _lock = threading.RLock()
    _events: dict[str, threading.Event] = {}

    @classmethod
    def _event_for(cls, user_id: str) -> threading.Event:
        with cls._lock:
            event = cls._events.get(user_id)
            if event is None:
                event = threading.Event()
                cls._events[user_id] = event
            return event

    @classmethod
    def cancel_user(cls, user_id: str) -> None:
        cls._event_for(user_id).set()

    @classmethod
    def clear_user(cls, user_id: str) -> None:
        with cls._lock:
            event = cls._events.get(user_id)
            if event is not None:
                event.clear()

    @classmethod
    def is_cancelled(cls, user_id: str | None) -> bool:
        if not user_id:
            return False
        with cls._lock:
            event = cls._events.get(user_id)
            return bool(event and event.is_set())

    @classmethod
    def clear_all(cls) -> None:
        with cls._lock:
            for event in cls._events.values():
                event.clear()
            cls._events.clear()


def _committed_kill_switch_flag(db: Session, user_id: str) -> bool:
    """Read committed User.policies bypassing session identity-map caching."""
    bind = db.get_bind()
    if bind is None:
        return False
    # Check using the session when no external snapshot ambiguity exists, and
    # use a short-lived connection read to see commits from other processes
    # (e.g., API flipping kill switch while a worker transaction is open).
    row = db.execute(select(User.policies).where(User.id == user_id)).first()
    if row and bool((row[0] or {}).get(KILL_SWITCH_KEY, False)):
        return True
    if db.in_transaction():
        try:
            with bind.connect() as conn:
                ext_row = conn.execute(
                    select(User.policies).where(User.id == user_id)
                ).first()
                if ext_row and bool((ext_row[0] or {}).get(KILL_SWITCH_KEY, False)):
                    return True
        except Exception:
            pass
    return False


def kill_switch_active(user: User | None, db: Session | None = None) -> bool:
    """Return True if execution is halted by env, in-process signal, or DB state."""
    if settings.kill_switch:
        return True
    if user is None:
        return False
    if CancellationRegistry.is_cancelled(user.id):
        return True
    if bool((user.policies or {}).get(KILL_SWITCH_KEY, False)):
        return True
    if db is not None and _committed_kill_switch_flag(db, user.id):
        return True
    return False


def set_kill_switch(
    user: User, active: bool, *, reason: str | None = None
) -> None:
    """Persist kill-switch state on the user record and update runtime signals."""
    policies = dict(user.policies or {})
    now_iso = datetime.now(timezone.utc).isoformat()
    policies[KILL_SWITCH_KEY] = bool(active)
    if active:
        if reason:
            policies[KILL_SWITCH_REASON_KEY] = reason
        policies[KILL_SWITCH_AT_KEY] = now_iso
        CancellationRegistry.cancel_user(user.id)
    else:
        policies.pop(KILL_SWITCH_REASON_KEY, None)
        policies[CIRCUIT_BREAKER_RESET_KEY] = now_iso
        CancellationRegistry.clear_user(user.id)
    user.policies = policies


def engage_kill_switch(
    db: Session,
    user: User,
    *,
    active: bool,
    reason: str | None = None,
    actor: str = "user",
) -> dict[str, Any]:
    """Activate or release the kill switch and atomically stop all pending work."""
    set_kill_switch(user, active, reason=reason)
    now = datetime.now(timezone.utc)
    cancel_reason = reason or "kill switch active"

    cancelled_actions = 0
    cancelled_workflows = 0
    cancelled_approvals = 0

    if active:
        for action in db.scalars(
            select(Action).where(
                Action.user_id == user.id,
                Action.state.notin_(list(C.TERMINAL_ACTION_STATES)),
            )
        ):
            action.state = C.ACTION_CANCELLED
            action.error = cancel_reason
            cancelled_actions += 1

        for workflow in db.scalars(
            select(Workflow).where(
                Workflow.user_id == user.id,
                Workflow.status.in_(
                    [
                        C.WORKFLOW_RUNNING,
                        C.WORKFLOW_WAITING,
                        C.WORKFLOW_AWAITING_APPROVAL,
                    ]
                ),
            )
        ):
            workflow.status = C.WORKFLOW_CANCELLED
            workflow.error = cancel_reason
            cancelled_workflows += 1

        for approval in db.scalars(
            select(Approval).where(
                Approval.user_id == user.id,
                Approval.decision.is_(None),
            )
        ):
            approval.decision = "cancelled"
            approval.decided_by = actor
            approval.decided_at = now
            approval.note = cancel_reason
            cancelled_approvals += 1

    audit.record(
        db,
        user.id,
        C.AUDIT_SECURITY,
        f"Kill switch {'activated' if active else 'released'}"
        + (f" ({reason})" if active and reason else ""),
        detail={
            "reason": reason,
            "cancelled_actions": cancelled_actions,
            "cancelled_workflows": cancelled_workflows,
            "cancelled_approvals": cancelled_approvals,
        },
        actor=actor,
        severity="critical" if active else "warning",
    )
    db.flush()
    return {
        "active": active,
        "cancelled_actions": cancelled_actions,
        "cancelled_workflows": cancelled_workflows,
        "cancelled_approvals": cancelled_approvals,
    }
