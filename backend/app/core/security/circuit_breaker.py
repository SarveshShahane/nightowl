"""Automated circuit breakers.

Manual kill switches stop an operator-observed problem; circuit breakers stop
fast automated anomalies before they burn budgets or compound failures.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.control import (
    CIRCUIT_BREAKER_RESET_KEY,
    engage_kill_switch,
    kill_switch_active,
)
from app.core.dates import ensure_utc
from app.db.models import Action, Event, User, Workflow
from app.observability import audit

DEFAULT_CIRCUIT_BREAKERS = {
    "enabled": True,
    "injection_burst_limit": 3,
    "injection_window_minutes": 10,
    "failure_burst_limit": 3,
    "failure_window_minutes": 15,
    "workflow_failure_limit": 3,
    "workflow_window_minutes": 15,
}


@dataclass(frozen=True)
class CircuitBreakerResult:
    tripped: bool
    rule: str | None = None
    reason: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)


def _window_start(now: datetime, minutes: int, reset_iso: str | None) -> datetime:
    since = now - timedelta(minutes=minutes)
    if reset_iso:
        try:
            reset_at = ensure_utc(datetime.fromisoformat(reset_iso))
            if reset_at > since:
                return reset_at
        except ValueError:
            pass
    return since


def _config(user: User) -> dict[str, Any]:
    raw = (user.policies or {}).get("circuit_breakers")
    merged = dict(DEFAULT_CIRCUIT_BREAKERS)
    if isinstance(raw, dict):
        merged.update(raw)
    return merged


def evaluate_circuit_breakers(
    db: Session,
    user: User,
    *,
    trigger: str = "check",
    now: datetime | None = None,
) -> CircuitBreakerResult:
    """Check safety tripwires and auto-engage the kill switch if breached."""
    cfg = _config(user)
    if not cfg.get("enabled", True):
        return CircuitBreakerResult(tripped=False, metrics={"enabled": False})

    if kill_switch_active(user, db):
        return CircuitBreakerResult(tripped=False, metrics={"already_stopped": True})

    now = now or datetime.now(timezone.utc)
    reset_iso = (user.policies or {}).get(CIRCUIT_BREAKER_RESET_KEY)

    inj_since = _window_start(
        now, int(cfg.get("injection_window_minutes", 10)), reset_iso
    )
    fail_since = _window_start(
        now, int(cfg.get("failure_window_minutes", 15)), reset_iso
    )
    wf_since = _window_start(
        now, int(cfg.get("workflow_window_minutes", 15)), reset_iso
    )

    # Use Event.created_at (server observation time), never spoofable email Date.
    quarantined_recent = (
        db.scalar(
            select(func.count(Event.id)).where(
                Event.user_id == user.id,
                Event.content_trust == "suspicious",
                Event.created_at >= inj_since,
            )
        )
        or 0
    )

    failed_actions_recent = (
        db.scalar(
            select(func.count(Action.id)).where(
                Action.user_id == user.id,
                Action.state.in_([C.ACTION_FAILED, C.ACTION_ESCALATED]),
                Action.proposed_at >= fail_since,
            )
        )
        or 0
    )

    failed_workflows_recent = (
        db.scalar(
            select(func.count(Workflow.id)).where(
                Workflow.user_id == user.id,
                Workflow.status == C.WORKFLOW_FAILED,
                Workflow.updated_at >= wf_since,
            )
        )
        or 0
    )

    metrics = {
        "trigger": trigger,
        "quarantined_recent": quarantined_recent,
        "failed_actions_recent": failed_actions_recent,
        "failed_workflows_recent": failed_workflows_recent,
    }

    tripped_rule: str | None = None
    if quarantined_recent >= int(cfg.get("injection_burst_limit", 3)):
        tripped_rule = "injection_burst"
    elif failed_actions_recent >= int(cfg.get("failure_burst_limit", 3)):
        tripped_rule = "failure_burst"
    elif failed_workflows_recent >= int(cfg.get("workflow_failure_limit", 3)):
        tripped_rule = "runaway_workflow_failures"

    if not tripped_rule:
        return CircuitBreakerResult(tripped=False, metrics=metrics)

    reason = f"circuit_breaker:{tripped_rule}"
    audit.record(
        db,
        user.id,
        C.AUDIT_SECURITY,
        f"Circuit breaker tripped ({tripped_rule}) — engaging kill switch",
        detail={"rule": tripped_rule, "metrics": metrics},
        actor="circuit_breaker",
        severity="critical",
    )
    engage_kill_switch(
        db, user, active=True, reason=reason, actor="circuit_breaker"
    )
    return CircuitBreakerResult(
        tripped=True, rule=tripped_rule, reason=reason, metrics=metrics
    )
