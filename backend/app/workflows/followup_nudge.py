"""Overdue commitment follow-up nudge workflow."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core import constants as C
from app.db.models import Action, Commitment, Conversation, Event, Message, Person
from app.observability import audit
from app.workflows.common import (
    ensure_utc,
    gate_action,
    human_when,
    iso,
    slack_reply_target_from_event,
)
from app.workflows.runtime import (
    STEP_CONTINUE,
    STEP_DONE,
    STEP_FAILED,
    StepContext,
    StepOutcome,
)

MAX_NUDGES = 3
NUDGE_COOLDOWN = timedelta(hours=48)


def check_commitment_state(ctx: StepContext) -> StepOutcome:
    """Verify the commitment is still open, owed to the user, and eligible for nudging."""
    data = ctx.data
    commitment = (
        ctx.db.get(Commitment, data.get("commitment_id"))
        if data.get("commitment_id")
        else None
    )
    if commitment is None:
        return StepOutcome(STEP_FAILED, error="commitment_not_found")
    if commitment.status not in ("pending", "overdue"):
        return StepOutcome(STEP_DONE, note=f"commitment already {commitment.status}")

    now = datetime.now(timezone.utc)
    if not data.get("manual"):
        if (commitment.nudge_count or 0) >= MAX_NUDGES:
            return StepOutcome(STEP_DONE, note="max nudges reached")
        if commitment.last_nudged_at and ensure_utc(commitment.last_nudged_at) > now - NUDGE_COOLDOWN:
            return StepOutcome(STEP_DONE, note="nudge cooldown active")

    person = (
        ctx.db.get(Person, commitment.counterparty_person_id)
        if commitment.counterparty_person_id
        else None
    )
    slack_target = None
    if commitment.source_kind == "message" and commitment.source_id:
        src_msg = ctx.db.get(Message, commitment.source_id)
        if src_msg and src_msg.source == "slack":
            ev = ctx.db.scalar(
                select(Event).where(
                    Event.user_id == ctx.user.id,
                    Event.source == "slack",
                    Event.external_id == src_msg.external_id,
                )
            )
            conv = ctx.db.get(Conversation, src_msg.conversation_id) if src_msg.conversation_id else None
            tk = next((k for k in (conv.thread_keys if conv else []) if str(k).startswith("slack:")), None)
            slack_target = slack_reply_target_from_event(ev, tk)

    recipient_email = (person.emails or [None])[0] if person else None
    if not slack_target and not recipient_email:
        return StepOutcome(STEP_FAILED, error="no_counterparty_email")

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "recipient_email": recipient_email,
            "slack_target": slack_target,
            "recipient_name": person.name if person else "there",
            "description": commitment.description,
            "deadline_iso": iso(commitment.deadline),
            "nudge_index": (commitment.nudge_count or 0) + 1,
        },
        note="commitment eligible for follow-up nudge",
    )


def compose_and_propose_nudge(ctx: StepContext) -> StepOutcome:
    """Draft a polite reminder and propose it through the PolicyEngine."""
    data = ctx.data
    if data.get("nudge_action_id"):
        return StepOutcome(STEP_CONTINUE, note="nudge action already proposed")

    description = data.get("description", "the open item")
    due_str = (
        human_when(data.get("deadline_iso"), ctx.user.timezone)
        if data.get("deadline_iso")
        else "soon"
    )
    nudge_idx = data.get("nudge_index", 1)
    slack_target = data.get("slack_target")

    if slack_target:
        _, body = ctx.provider.compose_reply(
            channel_type="slack",
            intent="commitment_followup",
            recipient_name=data.get("recipient_name") or "there",
            user_name=ctx.user.name,
            subject=f"Following up: {description[:60]}",
            facts={
                "description": description,
                "deadline": due_str,
                "reply_draft": f"Hey {data.get('recipient_name') or 'there'}, quick follow-up on: {description} (due {due_str}).",
            },
        )
        action, verdict = ctx.engine.propose(
            C.ACTION_POST_MESSAGE,
            {
                **slack_target,
                "text": body,
                "is_routine_ack": False,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"commitment-nudge:{data['commitment_id']}:{nudge_idx}:{ctx.workflow.id}",
            note=f"follow-up nudge #{nudge_idx} via Slack",
        )
    else:
        subject, body = ctx.provider.compose_email(
            intent="commitment_followup",
            recipient_name=data.get("recipient_name") or "there",
            user_name=ctx.user.name,
            subject=f"Following up: {description[:60]}",
            facts={"description": description, "deadline": due_str},
        )

        action, verdict = ctx.engine.propose(
            C.ACTION_SEND_EMAIL,
            {
                "to": [data["recipient_email"]],
                "subject": subject,
                "body": body,
                "is_routine_ack": False,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"commitment-nudge:{data['commitment_id']}:{nudge_idx}:{ctx.workflow.id}",
            note=f"follow-up nudge #{nudge_idx}",
        )

    extra = {"nudge_policy": verdict.as_dict()}
    if action.state == C.ACTION_AWAITING_APPROVAL:
        _, blocked = gate_action(ctx, action, id_key="nudge_action_id", extra_updates=extra)
        assert blocked is not None
        return blocked
    if action.state == C.ACTION_REJECTED:
        return StepOutcome(
            STEP_FAILED,
            updates={"nudge_action_id": action.id, **extra},
            error=action.error or "nudge_rejected",
        )
    return StepOutcome(STEP_CONTINUE, updates={"nudge_action_id": action.id, **extra})


def execute_nudge(ctx: StepContext) -> StepOutcome:
    """Execute the nudge email and increment commitment cooldown metadata."""
    data = ctx.data
    action = ctx.db.get(Action, data.get("nudge_action_id")) if data.get("nudge_action_id") else None
    if action is None:
        return StepOutcome(STEP_FAILED, error="nudge_action_missing")

    action, gated = gate_action(ctx, action, id_key="nudge_action_id", fail_on_reject=True)
    if gated is not None:
        return gated
    assert action is not None

    if action.state != C.ACTION_SUCCEEDED:
        return StepOutcome(STEP_FAILED, error=action.error or f"nudge_{action.state}")

    commitment = ctx.db.get(Commitment, data.get("commitment_id"))
    if commitment:
        commitment.last_nudged_at = datetime.now(timezone.utc)
        commitment.nudge_count = (commitment.nudge_count or 0) + 1
        ctx.db.flush()

        ctx.memory.write(
            layer=C.MEMORY_PROSPECTIVE,
            kind="commitment_nudge",
            subject=f"Follow-up sent: {commitment.description[:90]}",
            content=(
                f"Followed up with {data.get('recipient_name', 'contact')} regarding "
                f"{commitment.description} (nudge #{commitment.nudge_count})."
            ),
            confidence=0.9,
            status=C.MEMORY_CONFIRMED,
            source_kind="commitment",
            source_id=commitment.id,
            related={"commitment_id": commitment.id, "project_id": commitment.project_id},
            tags=["commitment", "follow-up", "nudge"],
        )

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_EXECUTE,
        f"Sent commitment follow-up nudge to {data.get('recipient_email') or (data.get('slack_target') or {}).get('channel')}",
        detail={"commitment_id": data.get("commitment_id"), "action_id": action.id},
        workflow_id=ctx.workflow.id,
        action_id=action.id,
    )
    return StepOutcome(STEP_DONE, updates={"nudge_sent": True}, note="follow-up nudge sent")
