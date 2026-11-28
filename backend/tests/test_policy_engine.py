"""Policy engine: the authority that model confidence cannot bypass."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core import constants as C
from app.core.policies.engine import PolicyContext, PolicyEngine

NOW = datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc)  # Tue 10:00 in New York


def engine(**overrides) -> PolicyEngine:
    defaults = dict(
        now=NOW,
        user_timezone="America/New_York",
        working_hours_start="09:00",
        working_hours_end="18:00",
        autonomy_ceiling=C.AUTONOMY_CONDITIONAL,
        policies={"internal_domains": ["northwind.dev"], "protected_recipients": ["boss@x.com"]},
    )
    defaults.update(overrides)
    return PolicyEngine(PolicyContext(**defaults))


def test_kill_switch_denies_everything():
    verdict = engine(kill_switch=True).evaluate(C.ACTION_CREATE_TASK, {"title": "x"})
    assert not verdict.allowed
    assert "policy.kill_switch_active" in verdict.reasons
    assert verdict.autonomy == C.AUTONOMY_APPROVAL


def test_high_risk_requires_approval():
    verdict = engine().evaluate(
        C.ACTION_SEND_EMAIL,
        {"to": ["a@northwind.dev"], "subject": "wire transfer", "body": "bank account 1234"},
    )
    assert verdict.allowed
    assert verdict.risk == C.RISK_HIGH
    assert verdict.autonomy == C.AUTONOMY_APPROVAL
    assert verdict.requires_approval
    assert "risk.sensitive_content" in verdict.reasons


def test_protected_recipient_needs_approval_even_for_autonomous_kinds():
    verdict = engine(
        policies={
            "action_autonomy": {C.ACTION_POST_MESSAGE: C.AUTONOMY_AUTONOMOUS},
            "protected_recipients": ["boss@x.com"],
        }
    ).evaluate(C.ACTION_POST_MESSAGE, {"to": ["boss@x.com"], "text": "hello"})
    assert verdict.allowed
    assert "risk.protected_recipient" in verdict.reasons
    assert verdict.requires_approval


def test_blocked_recipient_is_denied():
    verdict = engine(policies={"blocked_recipients": ["*@spam.io"]}).evaluate(
        C.ACTION_SEND_EMAIL, {"to": ["x@spam.io"], "subject": "hi", "body": "hi"}
    )
    assert not verdict.allowed
    assert "policy.recipient_blocked" in verdict.reasons


def test_private_attachment_blocked_unless_allowed():
    denied = engine().evaluate(
        C.ACTION_SEND_EMAIL,
        {"to": ["a@northwind.dev"], "subject": "doc", "attachments_private": True},
    )
    assert not denied.allowed
    assert "policy.private_documents_protected" in denied.reasons

    allowed = engine(policies={"allow_private_document_sharing": True}).evaluate(
        C.ACTION_SEND_EMAIL,
        {"to": ["a@northwind.dev"], "subject": "doc", "attachments_private": True},
    )
    assert allowed.allowed


def test_ceiling_narrows_but_never_widens():
    strict = engine(autonomy_ceiling=C.AUTONOMY_APPROVAL).evaluate(
        C.ACTION_CREATE_TASK, {"title": "x"}
    )
    assert strict.autonomy == C.AUTONOMY_APPROVAL

    loose = engine(autonomy_ceiling=C.AUTONOMY_AUTONOMOUS).evaluate(
        C.ACTION_CREATE_EVENT,
        {"title": "x", "starts_at": "2026-11-25T19:00:00+00:00", "ends_at": "2026-11-25T19:45:00+00:00"},
    )
    # The ceiling can loosen autonomy; the kind's own default still applies.
    assert loose.autonomy == C.AUTONOMY_CONDITIONAL


def test_quiet_hours_force_approval_for_outbound():
    night = datetime(2026, 11, 25, 3, 0, tzinfo=timezone.utc)  # 22:00 previous day in NY
    verdict = engine(now=night).evaluate(
        C.ACTION_SEND_EMAIL,
        {"to": ["a@northwind.dev"], "subject": "hi", "body": "hi", "is_routine_ack": True},
    )
    assert verdict.requires_approval
    assert "policy.outside_working_hours" in verdict.reasons


def test_ambiguous_request_requires_confirmation():
    verdict = engine().evaluate(
        C.ACTION_CREATE_EVENT,
        {
            "title": "Sync",
            "starts_at": "2026-11-25T19:00:00+00:00",
            "ends_at": "2026-11-25T19:45:00+00:00",
            "requires_user_confirmation": True,
        },
    )
    assert verdict.requires_approval
    assert "policy.request_ambiguity_requires_confirmation" in verdict.reasons


def test_routine_acknowledgement_can_be_conditional():
    verdict = engine(
        policies={"autonomous_routine_acknowledgements": True}
    ).evaluate(
        C.ACTION_SEND_EMAIL,
        {"to": ["a@northwind.dev"], "subject": "Re: sync", "body": "Confirmed for Wednesday, see you then.", "is_routine_ack": True},
    )
    assert verdict.autonomy == C.AUTONOMY_CONDITIONAL
    assert "autonomy.routine_ack" in verdict.reasons


def test_daily_autonomous_limit_forces_approval():
    verdict = engine(autonomous_actions_today=25, autonomous_daily_limit=25).evaluate(
        C.ACTION_CREATE_TASK, {"title": "x"}
    )
    assert verdict.requires_approval
    assert "policy.daily_autonomous_limit_reached" in verdict.reasons
