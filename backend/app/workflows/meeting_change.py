"""Meeting reschedule and cancellation workflow."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.context.resolver import busy_blocks
from app.core import constants as C
from app.db.models import Action, Conversation, Meeting, Person, Task
from app.intelligence.scheduling import find_slots
from app.observability import audit
from app.workflows.common import (
    attendee_timezones,
    collect_attendees,
    ensure_utc,
    gate_action,
    human_when,
    iso,
    parse_dt,
    slack_reply_target_from_event,
)
from app.workflows.runtime import (
    STEP_CONTINUE,
    STEP_DONE,
    STEP_FAILED,
    StepContext,
    StepOutcome,
)

_STOP_WORDS = {"re", "fwd", "fw", "meeting", "sync", "call", "our", "the", "this", "for", "with"}


def _title_keywords(text: str | None) -> set[str]:
    if not text:
        return set()
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) >= 3 and tok not in _STOP_WORDS
    }


def locate_meeting(ctx: StepContext) -> StepOutcome:
    """Resolve the existing scheduled meeting targeted by a reschedule/cancel email."""
    data = ctx.data
    analysis = data.get("analysis") or {}
    if not analysis:
        return StepOutcome(STEP_FAILED, error="meeting_change started without an analysis")

    change_kind = "cancel" if analysis.get("intent") == C.INTENT_MEETING_CANCEL else "reschedule"
    existing_id = data.get("target_meeting_id")
    if existing_id and ctx.db.get(Meeting, existing_id):
        return StepOutcome(STEP_CONTINUE, updates={"change_kind": change_kind}, note="target meeting located")

    conversation_id = data.get("conversation_id")
    person_id = data.get("person_id")
    project_id = data.get("project_id")

    target: Meeting | None = None
    if conversation_id:
        target = ctx.db.scalar(
            select(Meeting)
            .where(
                Meeting.user_id == ctx.user.id,
                Meeting.conversation_id == conversation_id,
                Meeting.status == C.MEETING_SCHEDULED,
            )
            .order_by(Meeting.starts_at.desc())
        )

    if target is None:
        query_words = _title_keywords(data.get("subject")) | _title_keywords(
            (analysis.get("meeting") or {}).get("purpose")
        )
        candidates = list(
            ctx.db.scalars(
                select(Meeting)
                .where(
                    Meeting.user_id == ctx.user.id,
                    Meeting.status == C.MEETING_SCHEDULED,
                )
                .order_by(Meeting.starts_at.asc())
            )
        )
        best_score = 0
        for candidate in candidates:
            score = 0
            if person_id and person_id in (candidate.attendee_person_ids or []):
                score += 4
            if project_id and candidate.project_id == project_id:
                score += 2
            cand_words = _title_keywords(candidate.title)
            score += 2 * len(query_words & cand_words)
            if score > best_score:
                best_score = score
                target = candidate
        if best_score < 2:
            target = None

    if target is None:
        task = Task(
            user_id=ctx.user.id,
            title=f"Clarify meeting change: {(data.get('subject') or 'request')[:80]}",
            description="Could not unambiguously match a scheduled meeting to modify.",
            status=C.TASK_TODO,
            priority=3,
            project_id=project_id,
            source_kind="workflow",
            source_id=ctx.workflow.id,
        )
        ctx.db.add(task)
        ctx.db.flush()
        audit.record(
            ctx.db,
            ctx.user.id,
            C.AUDIT_DECIDE,
            "No matching scheduled meeting found for reschedule/cancel request",
            detail={"subject": data.get("subject"), "change_kind": change_kind, "task_id": task.id},
            workflow_id=ctx.workflow.id,
            severity="warning",
        )
        return StepOutcome(
            STEP_FAILED,
            updates={"change_kind": change_kind, "clarification_task_id": task.id},
            error="target_meeting_not_found",
            note="Created clarification task because target meeting could not be matched",
        )

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "change_kind": change_kind,
            "target_meeting_id": target.id,
            "target_external_id": target.external_id,
            "previous_starts_at": iso(target.starts_at),
            "previous_ends_at": iso(target.ends_at),
        },
        note=f"matched meeting {target.title}",
    )


def choose_new_time(ctx: StepContext) -> StepOutcome:
    """Pick a replacement slot when rescheduling; skip cleanly for cancellations."""
    data = ctx.data
    if data.get("change_kind") == "cancel":
        return StepOutcome(STEP_CONTINUE, note="cancellation does not need a new time")
    if data.get("chosen_slot"):
        return StepOutcome(STEP_CONTINUE, note="replacement slot already chosen")

    meeting = ctx.db.get(Meeting, data.get("target_meeting_id"))
    if meeting is None:
        return StepOutcome(STEP_FAILED, error="target_meeting_missing")

    analysis = data.get("analysis") or {}
    meeting_signal = analysis.get("meeting") or {}
    person = ctx.db.get(Person, data.get("person_id")) if data.get("person_id") else None

    preferred: tuple[datetime, datetime] | None = None
    window = meeting_signal.get("window") or {}
    if window.get("start") and window.get("end"):
        try:
            preferred = (
                ensure_utc(datetime.fromisoformat(window["start"])),
                ensure_utc(datetime.fromisoformat(window["end"])),
            )
        except ValueError:
            preferred = None

    duration = int(meeting_signal.get("duration_minutes") or 0)
    if duration <= 0 and meeting.starts_at and meeting.ends_at:
        duration = max(15, int((meeting.ends_at - meeting.starts_at).total_seconds() // 60))
    duration = duration or 45

    slots = find_slots(
        now=datetime.now(timezone.utc),
        timezone_name=ctx.user.timezone,
        working_hours_start=ctx.user.working_hours_start,
        working_hours_end=ctx.user.working_hours_end,
        duration_minutes=duration,
        preferred_window=preferred,
        busy=busy_blocks(
            ctx.db,
            ctx.user,
            horizon_days=10,
            exclude_meeting_id=meeting.id,
        ),
        attendee_timezones=attendee_timezones(ctx, person),
        limit=3,
    )
    if not slots:
        return StepOutcome(STEP_FAILED, error="no_available_slot", note="no slot satisfied constraints")

    chosen = slots[0]
    needs_negotiation = any(
        r.startswith("outside_") or r == "overlaps_focus_block" for r in chosen.reasons
    )
    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "slots": [slot.as_dict() for slot in slots],
            "chosen_slot": chosen.as_dict(),
            "needs_negotiation": needs_negotiation,
            "preferred_window_present": preferred is not None,
        },
        note=f"chosen new slot {chosen.starts_at.isoformat()}",
    )


def prepare_change_action(ctx: StepContext) -> StepOutcome:
    """Propose update_calendar_event or cancel_calendar_event through the PolicyEngine."""
    data = ctx.data
    if data.get("change_action_id"):
        return StepOutcome(STEP_CONTINUE, note="change action already proposed")

    meeting = ctx.db.get(Meeting, data.get("target_meeting_id"))
    if meeting is None:
        return StepOutcome(STEP_FAILED, error="target_meeting_missing")

    change_kind = data.get("change_kind", "reschedule")
    analysis = data.get("analysis") or {}
    meeting_signal = analysis.get("meeting") or {}
    attendees, _ = collect_attendees(
        ctx.db,
        list(meeting.attendee_person_ids or []),
        extra_person_id=data.get("person_id"),
    )

    if change_kind == "cancel":
        action, verdict = ctx.engine.propose(
            C.ACTION_CANCEL_EVENT,
            {
                "external_id": meeting.external_id,
                "meeting_id": meeting.id,
                "title": meeting.title,
                "attendees": attendees,
                "reason": meeting_signal.get("evidence") or data.get("subject") or "Cancelled by request",
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-cancel:{ctx.workflow.id}",
            note=f"meeting change: cancel {meeting.title}",
        )
    else:
        chosen = data.get("chosen_slot") or {}
        if not chosen:
            return StepOutcome(STEP_FAILED, error="no_chosen_slot")
        action, verdict = ctx.engine.propose(
            C.ACTION_UPDATE_EVENT,
            {
                "external_id": meeting.external_id,
                "meeting_id": meeting.id,
                "title": meeting.title,
                "starts_at": chosen["starts_at"],
                "ends_at": chosen["ends_at"],
                "timezone": ctx.user.timezone,
                "attendees": attendees,
                "overlaps_focus_block": "overlaps_focus_block" in (chosen.get("reasons") or []),
                "requires_user_confirmation": (
                    bool(meeting_signal.get("ambiguous")) or bool(data.get("needs_negotiation"))
                ),
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-reschedule:{ctx.workflow.id}",
            note=f"meeting change: reschedule {meeting.title}",
        )

    extra = {"change_policy": verdict.as_dict()}
    if action.state == C.ACTION_AWAITING_APPROVAL:
        _, blocked = gate_action(ctx, action, id_key="change_action_id", extra_updates=extra)
        assert blocked is not None
        return blocked
    if action.state == C.ACTION_REJECTED:
        return StepOutcome(
            STEP_FAILED,
            updates={"change_action_id": action.id, **extra},
            error=action.error or "change_rejected",
        )
    return StepOutcome(STEP_CONTINUE, updates={"change_action_id": action.id, **extra})


def execute_change_action(ctx: StepContext) -> StepOutcome:
    """Execute and verify the calendar update or cancellation, then sync Meeting row."""
    data = ctx.data
    action = ctx.db.get(Action, data.get("change_action_id")) if data.get("change_action_id") else None
    if action is None:
        return StepOutcome(STEP_FAILED, error="change_action_missing")

    action, gated = gate_action(ctx, action, id_key="change_action_id", fail_on_reject=True)
    if gated is not None:
        return gated
    assert action is not None

    if action.state != C.ACTION_SUCCEEDED:
        return StepOutcome(STEP_FAILED, error=action.error or f"action_{action.state}")

    meeting = ctx.db.get(Meeting, data.get("target_meeting_id"))
    if meeting is None:
        return StepOutcome(STEP_FAILED, error="target_meeting_missing")

    verified = bool((action.verification or {}).get("verified"))
    change_kind = data.get("change_kind", "reschedule")
    if change_kind == "cancel":
        meeting.status = C.MEETING_CANCELLED
    else:
        meeting.starts_at = parse_dt(action.payload.get("starts_at"))
        meeting.ends_at = parse_dt(action.payload.get("ends_at"))
        meeting.status = C.MEETING_SCHEDULED

    meeting.external_id = meeting.external_id or (action.result or {}).get("external_id")
    meeting.verification_state = "verified" if verified else "unverified"
    ctx.db.flush()

    return StepOutcome(
        STEP_CONTINUE,
        updates={"change_verified": verified, "final_external_id": meeting.external_id},
        note=f"{change_kind} applied",
    )


def send_change_notice(ctx: StepContext) -> StepOutcome:
    """Notify attendees of the reschedule or cancellation."""
    data = ctx.data
    notice_id = data.get("notice_action_id")
    if notice_id:
        action = ctx.db.get(Action, notice_id)
        if action and action.state != C.ACTION_SUCCEEDED:
            action, gated = gate_action(ctx, action, id_key="notice_action_id", fail_on_reject=False)
            if gated is not None:
                return gated
        return StepOutcome(STEP_CONTINUE, updates={"notice_state": "sent"}, note="change notice sent")

    meeting = ctx.db.get(Meeting, data.get("target_meeting_id"))
    if meeting is None:
        return StepOutcome(STEP_FAILED, error="target_meeting_missing")

    _, emails = collect_attendees(
        ctx.db,
        list(meeting.attendee_person_ids or []),
        extra_person_id=data.get("person_id"),
    )
    slack_target = slack_reply_target_from_event(ctx.event, data.get("thread_key"))

    change_kind = data.get("change_kind", "reschedule")
    primary_person = ctx.db.get(Person, data.get("person_id")) if data.get("person_id") else None
    when_iso = iso(meeting.starts_at) if change_kind == "reschedule" else data.get("previous_starts_at")
    when_human = human_when(when_iso, ctx.user.timezone)

    if slack_target:
        fallback_msg = (
            f"Cancelled: {meeting.title} (previously {when_human})."
            if change_kind == "cancel"
            else f"Rescheduled {meeting.title} to {when_human}."
        )
        _, slack_text = ctx.provider.compose_reply(
            channel_type="slack",
            intent="meeting_cancelled" if change_kind == "cancel" else "meeting_rescheduled",
            recipient_name=primary_person.name if primary_person else "there",
            user_name=ctx.user.name,
            subject=meeting.title,
            facts={"title": meeting.title, "when_human": when_human, "reply_draft": fallback_msg},
        )
        action, verdict = ctx.engine.propose(
            C.ACTION_POST_MESSAGE,
            {
                **slack_target,
                "text": slack_text,
                "is_routine_ack": False,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-change-notice:{ctx.workflow.id}",
            note=f"meeting {change_kind}: notice Slack message",
        )
    else:
        if not emails:
            return StepOutcome(STEP_CONTINUE, updates={"notice_skipped": True}, note="no attendee emails")

        subject, body = ctx.provider.compose_email(
            intent="meeting_cancelled" if change_kind == "cancel" else "meeting_rescheduled",
            recipient_name=primary_person.name if primary_person else "there",
            user_name=ctx.user.name,
            subject=meeting.title,
            facts={"title": meeting.title, "when_human": when_human},
        )

        action, verdict = ctx.engine.propose(
            C.ACTION_SEND_EMAIL,
            {
                "to": emails,
                "subject": subject,
                "body": body,
                "thread_id": data.get("thread_key"),
                "in_reply_to": data.get("message_id"),
                "is_routine_ack": False,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-change-notice:{ctx.workflow.id}",
            note=f"meeting {change_kind}: notice email",
        )

    extra = {"notice_policy": verdict.as_dict()}
    action, gated = gate_action(
        ctx,
        action,
        id_key="notice_action_id",
        extra_updates=extra,
        fail_on_reject=False,
        reject_note="notice email denied by policy",
    )
    if gated is not None:
        return gated
    assert action is not None

    state_val = "sent" if action.state == C.ACTION_SUCCEEDED else action.state
    return StepOutcome(
        STEP_CONTINUE,
        updates={"notice_action_id": action.id, "notice_state": state_val, **extra},
        note=f"change notice {state_val}",
    )


def record_change_outcome(ctx: StepContext) -> StepOutcome:
    """Persist episodic memory, update conversation state, and record audit entry."""
    data = ctx.data
    meeting = ctx.db.get(Meeting, data.get("target_meeting_id"))
    change_kind = data.get("change_kind", "reschedule")

    if meeting:
        when_str = (
            "cancelled"
            if change_kind == "cancel"
            else f"moved to {human_when(iso(meeting.starts_at), ctx.user.timezone)}"
        )
        ctx.memory.write(
            layer=C.MEMORY_EPISODIC,
            kind=f"meeting_{change_kind}",
            subject=f"Meeting {change_kind}: {meeting.title}",
            content=f'"{meeting.title}" was {when_str}.',
            confidence=0.95,
            status=C.MEMORY_CONFIRMED,
            source_kind="workflow",
            source_id=meeting.id,
            related={"meeting_id": meeting.id, "project_id": meeting.project_id},
            tags=["meeting", change_kind],
        )

    conv_id = data.get("conversation_id")
    if conv_id:
        conv = ctx.db.get(Conversation, conv_id)
        if conv:
            conv.state = C.CONVERSATION_RESOLVED
            conv.open_question = None
            conv.last_activity_at = datetime.now(timezone.utc)
            conv.summary = (
                f"Meeting {change_kind}: {meeting.title if meeting else 'updated'}."
            )

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_EXECUTE,
        f"Completed meeting {change_kind} workflow",
        detail={
            "meeting_id": data.get("target_meeting_id"),
            "change_kind": change_kind,
            "notice_state": data.get("notice_state"),
        },
        workflow_id=ctx.workflow.id,
    )
    return StepOutcome(STEP_DONE, note=f"meeting {change_kind} complete")
