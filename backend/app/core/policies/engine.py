"""Deterministic policy engine.

The LLM proposes; this module decides. It is pure and synchronous so it can be
unit-tested exhaustively and reasoned about without a database or a model.

Precedence, highest first:
  1. Kill switch            → deny every external effect.
  2. Hard deny rules        → deny (protected recipients, private documents).
  3. Risk escalation        → high risk always needs approval.
  4. User autonomy policies → map action kind to autonomy.
  5. Global ceiling         → narrows autonomy, never widens it.
  6. Context rules          → quiet hours, rate limits, focus protection.

Every verdict carries machine-readable reason codes so the UI can explain *why*
NightOwl asked for approval instead of just saying that it did.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from app.core import constants as C


@dataclass(frozen=True)
class PolicyContext:
    """Everything the engine is allowed to consider."""

    now: datetime
    user_timezone: str = "UTC"
    working_hours_start: str = "09:00"
    working_hours_end: str = "18:00"
    distinguish_weekends: bool = True
    autonomous_actions_today: int = 0
    autonomous_daily_limit: int = 25
    kill_switch: bool = False
    autonomy_ceiling: str = C.AUTONOMY_CONDITIONAL
    require_approval_for_high_risk: bool = True
    policies: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PolicyVerdict:
    allowed: bool
    requires_approval: bool
    autonomy: str
    risk: str
    reasons: list[str]
    matched_rules: list[str]

    @property
    def effective_autonomy(self) -> str:
        if not self.allowed:
            return C.AUTONOMY_APPROVAL
        return self.autonomy

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "autonomy": self.autonomy,
            "risk": self.risk,
            "reasons": self.reasons,
            "matched_rules": self.matched_rules,
        }


# Base risk by action kind. Context can only raise this.
BASE_RISK: dict[str, str] = {
    C.ACTION_CREATE_EVENT: C.RISK_LOW,
    C.ACTION_CREATE_TASK: C.RISK_LOW,
    C.ACTION_REMEMBER: C.RISK_LOW,
    C.ACTION_POST_MESSAGE: C.RISK_LOW,
    C.ACTION_SEND_EMAIL: C.RISK_MEDIUM,
    C.ACTION_UPDATE_EVENT: C.RISK_MEDIUM,
    C.ACTION_CREATE_COMMENT: C.RISK_LOW,
    C.ACTION_APPROVE_PR: C.RISK_HIGH,
    C.ACTION_REJECT_PR: C.RISK_HIGH,
    C.ACTION_CANCEL_EVENT: C.RISK_HIGH,
}

DEFAULT_AUTONOMY: dict[str, str] = {
    C.ACTION_REMEMBER: C.AUTONOMY_AUTONOMOUS,
    C.ACTION_CREATE_TASK: C.AUTONOMY_AUTONOMOUS,
    C.ACTION_CREATE_EVENT: C.AUTONOMY_CONDITIONAL,
    C.ACTION_POST_MESSAGE: C.AUTONOMY_APPROVAL,
    C.ACTION_CREATE_COMMENT: C.AUTONOMY_APPROVAL,
    C.ACTION_APPROVE_PR: C.AUTONOMY_APPROVAL,
    C.ACTION_REJECT_PR: C.AUTONOMY_APPROVAL,
    C.ACTION_SEND_EMAIL: C.AUTONOMY_APPROVAL,
    C.ACTION_UPDATE_EVENT: C.AUTONOMY_APPROVAL,
    C.ACTION_CANCEL_EVENT: C.AUTONOMY_APPROVAL,
}

# Words that never appear in a low-risk outbound message. Their presence means a
# human should look, regardless of model confidence.
SENSITIVE_MARKERS = (
    "wire transfer",
    "bank account",
    "routing number",
    "credit card",
    "invoice total",
    "social security",
    "password",
    "api key",
    "sign the contract",
    "legal advice",
    "termination",
    "resign",
)

ROUTINE_ACK_MARKERS = (
    "confirmed for",
    "thanks, that works",
    "sounds good",
    "see you then",
    "calendar invite",
)


class PolicyEngine:
    """Evaluates one proposed action against one user's policies."""

    def __init__(self, ctx: PolicyContext):
        self.ctx = ctx

    # -- helpers -----------------------------------------------------------
    def _policy(self, key: str, default: Any) -> Any:
        return self.ctx.policies.get(key, default)

    def _local_now(self) -> datetime:
        try:
            tz = ZoneInfo(self.ctx.user_timezone)
        except Exception:
            tz = ZoneInfo("UTC")
        now = self.ctx.now
        if now.tzinfo is None:
            now = now.replace(tzinfo=ZoneInfo("UTC"))
        return now.astimezone(tz)

    def _in_working_hours(self) -> bool:
        local = self._local_now()
        if self.ctx.distinguish_weekends and local.weekday() >= 5:
            return False
        start = _parse_hhmm(self.ctx.working_hours_start)
        end = _parse_hhmm(self.ctx.working_hours_end)
        return start <= local.time() <= end

    # -- risk --------------------------------------------------------------
    def derive_risk(self, action_kind: str, payload: dict[str, Any]) -> tuple[str, list[str]]:
        risk = BASE_RISK.get(action_kind, C.RISK_MEDIUM)
        reasons: list[str] = []

        text = " ".join(
            str(payload.get(key, "")) for key in ("subject", "body", "title", "description")
        ).lower()

        if any(marker in text for marker in SENSITIVE_MARKERS):
            risk = C.RISK_HIGH
            reasons.append("risk.sensitive_content")

        recipients = _recipients(payload)
        protected = [str(item).lower() for item in self._policy("protected_recipients", [])]
        if any(_matches(recipient, protected) for recipient in recipients):
            risk = _raise(risk, C.RISK_MEDIUM)
            reasons.append("risk.protected_recipient")

        external_domains = [
            str(d).lower() for d in self._policy("internal_domains", [])
        ]
        if action_kind in (C.ACTION_SEND_EMAIL, C.ACTION_POST_MESSAGE) and external_domains:
            if recipients and not all(
                recipient.split("@")[-1] in external_domains for recipient in recipients
            ):
                risk = _raise(risk, C.RISK_MEDIUM)
                reasons.append("risk.external_recipient")

        if payload.get("sensitivity") in ("confidential", "restricted"):
            risk = C.RISK_HIGH
            reasons.append("risk.confidential_data")

        if action_kind == C.ACTION_CANCEL_EVENT and len(payload.get("attendees", [])) >= 2:
            risk = C.RISK_HIGH
            reasons.append("risk.multi_party_cancellation")

        if action_kind == C.ACTION_CREATE_EVENT:
            if len(payload.get("attendees", [])) >= 6:
                risk = _raise(risk, C.RISK_MEDIUM)
                reasons.append("risk.large_meeting")

        return risk, reasons

    # -- autonomy ----------------------------------------------------------
    def resolve_autonomy(self, action_kind: str, payload: dict[str, Any]) -> tuple[str, list[str]]:
        reasons: list[str] = []
        mapping = self._policy("action_autonomy", {}) or {}
        autonomy = mapping.get(action_kind) or DEFAULT_AUTONOMY.get(
            action_kind, C.AUTONOMY_APPROVAL
        )

        if action_kind in (C.ACTION_SEND_EMAIL, C.ACTION_POST_MESSAGE, C.ACTION_CREATE_COMMENT):
            text = f"{payload.get('subject', '')} {payload.get('body', '')} {payload.get('text', '')}".lower()
            if payload.get("is_routine_ack") or any(m in text for m in ROUTINE_ACK_MARKERS):
                if self._policy("autonomous_routine_acknowledgements", False):
                    autonomy = C.AUTONOMY_CONDITIONAL
                    reasons.append("autonomy.routine_ack")

        if action_kind == C.ACTION_CREATE_EVENT and not self._policy(
            "autonomous_scheduling", True
        ):
            autonomy = C.AUTONOMY_APPROVAL
            reasons.append("autonomy.scheduling_approval_required")

        # An ambiguous request (no concrete time agreed) must not be invented by
        # the agent, however good its guess is.
        if payload.get("requires_user_confirmation"):
            autonomy = _raise_autonomy(autonomy, C.AUTONOMY_APPROVAL)
            reasons.append("policy.request_ambiguity_requires_confirmation")

        # Ceiling narrows but never widens.
        if C.AUTONOMY_ORDER[autonomy] < C.AUTONOMY_ORDER[self.ctx.autonomy_ceiling]:
            autonomy = self.ctx.autonomy_ceiling
            reasons.append("autonomy.ceiling_applied")

        return autonomy, reasons

    # -- main --------------------------------------------------------------
    def evaluate(self, action_kind: str, payload: dict[str, Any]) -> PolicyVerdict:
        reasons: list[str] = []
        matched: list[str] = []

        risk, risk_reasons = self.derive_risk(action_kind, payload)
        reasons.extend(risk_reasons)

        # 1. Kill switch.
        if self.ctx.kill_switch:
            return PolicyVerdict(
                allowed=False,
                requires_approval=True,
                autonomy=C.AUTONOMY_APPROVAL,
                risk=risk,
                reasons=reasons + ["policy.kill_switch_active"],
                matched_rules=["kill_switch"],
            )

        # 2. Hard denies.
        if self._policy("block_all_outbound", False) and action_kind in (
            C.ACTION_SEND_EMAIL,
            C.ACTION_POST_MESSAGE,
            C.ACTION_CREATE_COMMENT,
        ):
            return PolicyVerdict(
                allowed=False,
                requires_approval=True,
                autonomy=C.AUTONOMY_APPROVAL,
                risk=risk,
                reasons=reasons + ["policy.outbound_blocked"],
                matched_rules=["block_all_outbound"],
            )

        blocklist = [str(item).lower() for item in self._policy("blocked_recipients", [])]
        if blocklist and any(_matches(r, blocklist) for r in _recipients(payload)):
            return PolicyVerdict(
                allowed=False,
                requires_approval=True,
                autonomy=C.AUTONOMY_APPROVAL,
                risk=C.RISK_HIGH,
                reasons=reasons + ["policy.recipient_blocked"],
                matched_rules=["blocked_recipients"],
            )

        if payload.get("attachments_private") and not self._policy(
            "allow_private_document_sharing", False
        ):
            return PolicyVerdict(
                allowed=False,
                requires_approval=True,
                autonomy=C.AUTONOMY_APPROVAL,
                risk=C.RISK_HIGH,
                reasons=reasons + ["policy.private_documents_protected"],
                matched_rules=["private_documents"],
            )

        # 3. Autonomy resolution.
        autonomy, autonomy_reasons = self.resolve_autonomy(action_kind, payload)
        reasons.extend(autonomy_reasons)

        # 4. Protected people always get a human in the loop, whatever the risk.
        if "risk.protected_recipient" in reasons:
            autonomy = _raise_autonomy(autonomy, C.AUTONOMY_APPROVAL)
            reasons.append("policy.protected_recipient_requires_approval")
            matched.append("protected_recipient")

        # 5. High risk always escalates.
        if risk == C.RISK_HIGH and self.ctx.require_approval_for_high_risk:
            autonomy = C.AUTONOMY_APPROVAL
            reasons.append("policy.high_risk_requires_approval")
            matched.append("high_risk")

        # 5. Quiet hours: outbound communication needs a human.
        if action_kind in (C.ACTION_SEND_EMAIL, C.ACTION_POST_MESSAGE, C.ACTION_CREATE_COMMENT):
            if self._policy("respect_quiet_hours", True) and not self._in_working_hours():
                autonomy = _raise_autonomy(autonomy, C.AUTONOMY_APPROVAL)
                reasons.append("policy.outside_working_hours")
                matched.append("quiet_hours")

        # 6. Focus protection for scheduling.
        if action_kind in (C.ACTION_CREATE_EVENT, C.ACTION_UPDATE_EVENT):
            if payload.get("overlaps_focus_block"):
                autonomy = _raise_autonomy(autonomy, C.AUTONOMY_APPROVAL)
                reasons.append("policy.protects_focus_time")
                matched.append("focus_time")

        # 7. Daily autonomous budget.
        if self.ctx.autonomous_actions_today >= self.ctx.autonomous_daily_limit:
            autonomy = _raise_autonomy(autonomy, C.AUTONOMY_APPROVAL)
            reasons.append("policy.daily_autonomous_limit_reached")
            matched.append("daily_limit")

        if not reasons:
            reasons.append("policy.all_checks_passed")

        return PolicyVerdict(
            allowed=True,
            requires_approval=autonomy == C.AUTONOMY_APPROVAL,
            autonomy=autonomy,
            risk=risk,
            reasons=reasons,
            matched_rules=matched,
        )


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _parse_hhmm(value: str) -> time:
    try:
        hour, minute = value.split(":")
        return time(int(hour), int(minute))
    except Exception:
        return time(9, 0)


def _raise(risk: str, candidate: str) -> str:
    return risk if C.RISK_ORDER[risk] >= C.RISK_ORDER[candidate] else candidate


def _raise_autonomy(autonomy: str, candidate: str) -> str:
    return autonomy if C.AUTONOMY_ORDER[autonomy] >= C.AUTONOMY_ORDER[candidate] else candidate


def _recipients(payload: dict[str, Any]) -> list[str]:
    raw = payload.get("to") or payload.get("recipients") or []
    if isinstance(raw, str):
        raw = [raw]
    recipients = [str(item).lower() for item in raw if item]
    for attendee in payload.get("attendees", []) or []:
        if isinstance(attendee, dict) and attendee.get("email"):
            recipients.append(str(attendee["email"]).lower())
        elif isinstance(attendee, str) and "@" in attendee:
            recipients.append(attendee.lower())
    return recipients


def _matches(value: str, patterns: list[str]) -> bool:
    """Match a full address, a domain, or a domain suffix rule (`*@corp.com`)."""
    value = value.lower()
    for pattern in patterns:
        if pattern.startswith("*@"):
            if value.endswith(pattern[1:]):
                return True
        elif pattern.startswith("@"):
            if value.endswith(pattern):
                return True
        elif value == pattern or value.endswith("@" + pattern):
            return True
    return False
