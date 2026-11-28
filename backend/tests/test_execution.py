"""Action lifecycle: idempotency, reconcile-before-retry, kill switch, escalation."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.core import constants as C
from app.core.config.settings import settings
from app.db.models import Action, Approval, ExternalRecord, Meeting, Task
from app.execution.engine import ExecutionEngine
from app.integrations.mock import MockProviderState

EVENT_PAYLOAD = {
    "title": "Design review",
    "starts_at": "2026-12-09T19:00:00+00:00",
    "ends_at": "2026-12-09T19:45:00+00:00",
    "timezone": "America/New_York",
    "attendees": [{"email": "priya@northwind.dev", "name": "Priya Raman"}],
}


def make_event_action(db, user, key: str = "test-key-1") -> Action:
    action = Action(
        user_id=user.id,
        kind=C.ACTION_CREATE_EVENT,
        risk=C.RISK_LOW,
        autonomy=C.AUTONOMY_CONDITIONAL,
        state=C.ACTION_VALIDATED,
        payload=dict(EVENT_PAYLOAD),
        idempotency_key=key,
    )
    db.add(action)
    db.commit()
    return action


def records(db) -> list[ExternalRecord]:
    return list(db.scalars(select(ExternalRecord)))


def test_email_is_gated_behind_approval_and_then_verified(db, user):
    engine = ExecutionEngine(db, user)
    action, verdict = engine.propose(
        C.ACTION_SEND_EMAIL,
        {"to": ["someone@external.example"], "subject": "Hello", "body": "Body"},
    )
    assert action.state == C.ACTION_AWAITING_APPROVAL
    assert verdict.requires_approval

    approval = db.scalar(select(Approval).where(Approval.action_id == action.id))
    assert approval is not None

    with pytest.raises(Exception):
        engine.execute(action)  # cannot execute without a decision

    engine.decide(approval.id, approved=True, decided_by="test")
    executed = engine.execute(action)
    assert executed.state == C.ACTION_SUCCEEDED
    assert executed.verification["verified"] is True
    assert executed.verified_at is not None
    assert len(records(db)) == 1


def test_timeout_after_commit_is_reconciled_not_duplicated(db, user):
    action = make_event_action(db, user, key="timeout-after")
    MockProviderState.inject_fault(
        "google_calendar", C.ACTION_CREATE_EVENT, "timeout_after_commit"
    )

    result = ExecutionEngine(db, user).execute(action)

    assert result.state == C.ACTION_SUCCEEDED
    assert result.attempts == 1, "a known-applied effect must not be retried"
    assert len(records(db)) == 1, "no duplicate calendar event may exist"


def test_timeout_before_commit_retries_once(db, user):
    action = make_event_action(db, user, key="timeout-before")
    MockProviderState.inject_fault(
        "google_calendar", C.ACTION_CREATE_EVENT, "timeout_before_commit"
    )

    result = ExecutionEngine(db, user).execute(action)

    assert result.state == C.ACTION_SUCCEEDED
    assert result.attempts == 2
    assert len(records(db)) == 1


def test_rate_limit_backs_off_then_succeeds(db, user):
    action = make_event_action(db, user, key="rate-limited")
    MockProviderState.inject_fault("google_calendar", C.ACTION_CREATE_EVENT, "rate_limit")

    result = ExecutionEngine(db, user).execute(action)

    assert result.state == C.ACTION_SUCCEEDED
    assert result.attempts == 2


def test_provider_rejection_fails_without_retry(db, user):
    action = make_event_action(db, user, key="rejected")
    MockProviderState.inject_fault("google_calendar", C.ACTION_CREATE_EVENT, "reject")

    result = ExecutionEngine(db, user).execute(action)

    assert result.state == C.ACTION_FAILED
    assert result.attempts == 1
    assert "rejected" in (result.error or "")


def test_kill_switch_stops_queued_action(db, user):
    action = make_event_action(db, user, key="killed")
    settings.kill_switch = True
    try:
        result = ExecutionEngine(db, user).execute(action)
    finally:
        settings.kill_switch = False

    assert result.state == C.ACTION_CANCELLED
    assert len(records(db)) == 0


def test_replay_does_not_create_a_second_effect(db, user):
    action = make_event_action(db, user, key="replay-key")

    # The provider already applied this exact effect (e.g. after a crash).
    MockProviderState("google_calendar").apply(
        C.ACTION_CREATE_EVENT,
        external_id="evt_existing",
        payload={**EVENT_PAYLOAD, "status": "confirmed"},
        idempotency_key=action.idempotency_key,
    )
    assert len(records(db)) == 1

    result = ExecutionEngine(db, user).execute(action)

    assert result.state == C.ACTION_SUCCEEDED
    assert len(records(db)) == 1


def test_internal_task_action_is_verified_by_read_after_write(db, user):
    engine = ExecutionEngine(db, user)
    action, _ = engine.propose(
        C.ACTION_CREATE_TASK, {"title": "Write the runbook", "priority": "high"}
    )
    result = engine.execute(action)

    assert result.state == C.ACTION_SUCCEEDED
    task = db.scalar(select(Task).where(Task.title == "Write the runbook"))
    assert task is not None
    assert result.verification["method"] == "internal.read_after_write"


def test_policy_denial_creates_no_effect(db, user):
    engine = ExecutionEngine(db, user)
    action, verdict = engine.propose(
        C.ACTION_SEND_EMAIL,
        {"to": ["areyes@university.edu"], "subject": "hi", "body": "hi"},
    )
    # Protected recipient: allowed only with approval, never autonomously.
    assert verdict.requires_approval or not verdict.allowed
    result = engine.execute(action) if action.state != C.ACTION_AWAITING_APPROVAL else action
    assert result.state in (C.ACTION_AWAITING_APPROVAL, C.ACTION_REJECTED)
    assert len(records(db)) == 0
