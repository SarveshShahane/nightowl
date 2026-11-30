"""Intelligent meeting lifecycle.

The first complete end-to-end workflow: an inbound conversation becomes a
verified calendar event, a sent confirmation, a briefing, and tracked follow-ups.

Step design notes:
  * Every step reads its own prior output from `workflow.context` and skips work
    that already happened, so resuming after a crash or an approval is safe.
  * Creating the event and sending the email are separate actions with separate
    policy decisions. A workflow can legitimately be allowed to schedule but not
    to send, and that is expressed here as two gates, not one.
  * Nothing is marked complete because an API returned 200 — `verify_action`
    re-reads provider state before the meeting is treated as scheduled.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.context.resolver import busy_blocks
from app.core import constants as C
from app.core.config.settings import settings
from app.core.dates import format_dt
from app.db.models import Action, Approval, Integration, Meeting, Person, Task
from app.execution.verification import verify_action
from app.intelligence.scheduling import find_slots
from app.observability import audit
from app.workflows.common import slack_reply_target_from_event
from app.workflows.runtime import STEP_BLOCKED, STEP_CONTINUE, STEP_DONE, STEP_FAILED, StepContext, StepOutcome


# --------------------------------------------------------------------------
# steps
# --------------------------------------------------------------------------
def gather_context(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    analysis = data.get("analysis") or {}
    if not analysis:
        return StepOutcome(STEP_FAILED, error="meeting workflow started without an analysis")

    project_id = data.get("project_id")
    person_id = data.get("person_id")

    from app.db.models import Commitment, Conversation, Decision, Project

    project = ctx.db.get(Project, project_id) if project_id else None
    person = ctx.db.get(Person, person_id) if person_id else None

    open_tasks = []
    open_commitments = []
    prior_meetings = []
    decisions = []

    if project:
        open_tasks = [
            {"id": t.id, "title": t.title, "status": t.status, "due_at": _iso(t.due_at)}
            for t in ctx.db.scalars(
                select(Task).where(
                    Task.user_id == ctx.user.id,
                    Task.project_id == project.id,
                    Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
                )
            )
        ]
        open_commitments = [
            {
                "id": c.id,
                "description": c.description,
                "status": c.status,
                "deadline": _iso(c.deadline),
                "direction": c.direction,
            }
            for c in ctx.db.scalars(
                select(Commitment).where(
                    Commitment.user_id == ctx.user.id,
                    Commitment.project_id == project.id,
                    Commitment.status.in_(["pending", "overdue"]),
                )
            )
        ]
        decisions = [
            {"id": d.id, "statement": d.statement, "status": d.status}
            for d in ctx.db.scalars(
                select(Decision).where(
                    Decision.user_id == ctx.user.id, Decision.project_id == project.id
                )
            )
        ]

    if person:
        prior_meetings = [
            {
                "id": m.id,
                "title": m.title,
                "starts_at": _iso(m.starts_at),
                "status": m.status,
            }
            for m in ctx.db.scalars(
                select(Meeting).where(
                    Meeting.user_id == ctx.user.id,
                    Meeting.status.in_([C.MEETING_SCHEDULED, C.MEETING_COMPLETED]),
                )
            )
            if m.id != data.get("meeting_id")
        ][:3]

    recalled = ctx.memory.recall(
        f"{project.name if project else ''} {person.name if person else ''} {analysis.get('meeting', {}).get('purpose', '')}",
        limit=5,
    )

    brief = {
        "project": {"id": project.id, "name": project.name, "deadline": _iso(project.deadline)} if project else None,
        "person": {"id": person.id, "name": person.name, "org": person.org, "timezone": person.timezone} if person else None,
        "open_tasks": open_tasks,
        "open_commitments": open_commitments,
        "prior_meetings": prior_meetings,
        "decisions": decisions,
        "memories": [
            {
                "id": item["memory"].id,
                "subject": item["memory"].subject,
                "content": item["memory"].content,
                "status": item["memory"].status,
                "score": item["score"],
            }
            for item in recalled
        ],
    }

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_UNDERSTAND,
        "Reconstructed meeting context",
        detail={
            "workflow_id": ctx.workflow.id,
            "project": brief["project"],
            "open_tasks": len(open_tasks),
            "open_commitments": len(open_commitments),
            "memories": len(brief["memories"]),
        },
        workflow_id=ctx.workflow.id,
    )

    return StepOutcome(
        STEP_CONTINUE,
        updates={"brief": brief},
        note=f"context: {len(open_tasks)} open tasks, {len(open_commitments)} commitments",
    )


def choose_time(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    if data.get("chosen_slot"):
        return StepOutcome(STEP_CONTINUE, note="slot already chosen")

    analysis = data.get("analysis") or {}
    meeting = analysis.get("meeting") or {}
    person_id = data.get("person_id")
    person = ctx.db.get(Person, person_id) if person_id else None

    preferred: tuple[datetime, datetime] | None = None
    window = meeting.get("window")
    if window and window.get("start"):
        try:
            preferred = (
                datetime.fromisoformat(window["start"]),
                datetime.fromisoformat(window["end"]),
            )
        except (ValueError, TypeError):
            preferred = None

    slots = find_slots(
        now=datetime.now(timezone.utc),
        timezone_name=ctx.user.timezone,
        working_hours_start=ctx.user.working_hours_start,
        working_hours_end=ctx.user.working_hours_end,
        duration_minutes=int(meeting.get("duration_minutes") or 45),
        preferred_window=preferred,
        busy=busy_blocks(ctx.db, ctx.user, horizon_days=10),
        attendee_timezones=_attendee_timezones(ctx, person),
        limit=3,
    )

    if not slots:
        return StepOutcome(
            STEP_FAILED,
            error="no_available_slot",
            note="No slot satisfied the constraints; escalating to the user.",
        )

    chosen = slots[0]
    # If the best slot had to bend the request (timezone floor, focus block,
    # requested window), a human confirms rather than the agent deciding.
    needs_negotiation = any(
        reason.startswith("outside_") or reason == "overlaps_focus_block"
        for reason in chosen.reasons
    )
    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_DECIDE,
        f"Evaluated {len(slots)} candidate slots; selected {chosen.starts_at.isoformat()}",
        detail={
            "workflow_id": ctx.workflow.id,
            "score": chosen.score,
            "reasons": chosen.reasons,
            "alternatives": [s.as_dict() for s in slots[1:]],
        },
        workflow_id=ctx.workflow.id,
    )

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "slots": [slot.as_dict() for slot in slots],
            "chosen_slot": chosen.as_dict(),
            "preferred_window_present": preferred is not None,
            "needs_negotiation": needs_negotiation,
        },
        note=f"chosen {chosen.starts_at.isoformat()}",
    )


def _google_calendar_available(db, user_id: str) -> bool:
    if settings.integration_mode != "live":
        return True
    rows = db.scalars(
        select(Integration).where(
            Integration.user_id == user_id,
            Integration.provider.in_(["google_calendar", "gmail"]),
        )
    )
    return any(
        row.status != C.INTEGRATION_DISCONNECTED and bool(row.encrypted_refresh_token)
        for row in rows
    )


def prepare_event_action(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    if data.get("calendar_skipped"):
        return StepOutcome(STEP_CONTINUE, note="calendar skipped (Google disconnected)")
    if data.get("event_action_id"):
        return StepOutcome(STEP_CONTINUE, note="calendar action already proposed")

    slack_target = slack_reply_target_from_event(ctx.event, data.get("thread_key"))
    if slack_target and not _google_calendar_available(ctx.db, ctx.user.id):
        audit.record(
            ctx.db,
            ctx.user.id,
            C.AUDIT_POLICY,
            "Google Calendar not connected; skipping calendar event and replying in Slack",
            workflow_id=ctx.workflow.id,
            severity="warning",
        )
        return StepOutcome(
            STEP_CONTINUE,
            updates={"calendar_skipped": True, "calendar_unavailable": True},
            note="Google Calendar disconnected; proceeding directly to Slack reply",
        )

    analysis = data.get("analysis") or {}
    meeting_signal = analysis.get("meeting") or {}
    chosen = data.get("chosen_slot") or {}
    brief = data.get("brief") or {}
    if not chosen:
        return StepOutcome(STEP_FAILED, error="no_chosen_slot")

    attendees = []
    person_id = data.get("person_id")
    person = ctx.db.get(Person, person_id) if person_id else None
    if person:
        email = (person.emails or [None])[0]
        if email:
            attendees.append({"email": email, "name": person.name})

    title = meeting_signal.get("title") or meeting_signal.get("purpose") or "Meeting"
    project = brief.get("project") or {}

    payload = {
        "title": title,
        "starts_at": chosen["starts_at"],
        "ends_at": chosen["ends_at"],
        "timezone": ctx.user.timezone,
        "attendees": attendees,
        "description": _event_description(title, brief),
        "project_id": project.get("id"),
        "conversation_id": data.get("conversation_id"),
        "overlaps_focus_block": "overlaps_focus_block" in (chosen.get("reasons") or []),
        # A request without a concrete time must not be silently invented.
        "requires_user_confirmation": bool(meeting_signal.get("ambiguous"))
        or not data.get("preferred_window_present", False)
        or bool(data.get("needs_negotiation")),
    }

    action, verdict = ctx.engine.propose(
        C.ACTION_CREATE_EVENT,
        payload,
        workflow_id=ctx.workflow.id,
        idempotency_key=f"meeting-create:{ctx.workflow.id}",
        note="meeting lifecycle: create calendar event",
    )

    updates = {"event_action_id": action.id, "calendar_policy": verdict.as_dict()}

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = _approval_for_action(ctx, action.id)
        return StepOutcome(
            STEP_BLOCKED,
            updates=updates,
            note="calendar event needs approval",
            approval_id=approval.id if approval else None,
        )
    if action.state in (C.ACTION_REJECTED,):
        return StepOutcome(STEP_FAILED, updates=updates, error=f"policy denied: {action.error}")

    return StepOutcome(STEP_CONTINUE, updates=updates, note=f"risk={verdict.risk}, autonomy={verdict.autonomy}")


def execute_event_action(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    if data.get("calendar_skipped"):
        return StepOutcome(STEP_CONTINUE, note="calendar skipped")
    action_id = data.get("event_action_id")
    if not action_id:
        return StepOutcome(STEP_FAILED, error="no calendar action to execute")

    action = ctx.db.get(Action, action_id)
    if action is None:
        return StepOutcome(STEP_FAILED, error="calendar action missing")

    if action.state in (C.ACTION_PROPOSED, C.ACTION_VALIDATED, C.ACTION_RECOVERING):
        action = ctx.engine.execute(action)

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = _approval_for_action(ctx, action.id)
        return StepOutcome(STEP_BLOCKED, note="awaiting approval", approval_id=approval.id if approval else None)
    if action.state != C.ACTION_SUCCEEDED:
        if (
            "Google account is not connected" in str(action.error or "")
            and slack_reply_target_from_event(ctx.event, data.get("thread_key"))
        ):
            audit.record(
                ctx.db,
                ctx.user.id,
                C.AUDIT_POLICY,
                "Google Calendar disconnected; continuing to Slack DM reply",
                detail={"action_id": action.id},
                workflow_id=ctx.workflow.id,
                severity="warning",
            )
            return StepOutcome(
                STEP_CONTINUE,
                updates={"calendar_skipped": True, "calendar_unavailable": True},
                note="calendar disconnected; replying in Slack",
            )
        return StepOutcome(STEP_FAILED, error=f"calendar action {action.state}: {action.error}")

    meeting = _upsert_meeting(ctx, action)
    return StepOutcome(
        STEP_CONTINUE,
        updates={"meeting_id": meeting.id, "calendar_external_id": action.result.get("external_id")},
        note=f"event {action.result.get('external_id')} created",
    )


def verify_event(ctx: StepContext) -> StepOutcome:
    if ctx.data.get("calendar_skipped"):
        return StepOutcome(STEP_CONTINUE, note="calendar skipped")
    action_id = ctx.data.get("event_action_id")
    action = ctx.db.get(Action, action_id) if action_id else None
    if action is None:
        return StepOutcome(STEP_FAILED, error="calendar action missing")

    result = verify_action(action)
    action.verification = result.as_dict()

    meeting_id = ctx.data.get("meeting_id")
    meeting = ctx.db.get(Meeting, meeting_id) if meeting_id else None

    if not result.verified:
        if meeting:
            meeting.verification_state = "unverified"
        return StepOutcome(
            STEP_FAILED,
            updates={"verification": result.as_dict()},
            error=f"could not verify calendar event: {', '.join(result.problems)}",
        )

    if meeting:
        meeting.verification_state = "verified"
        meeting.status = C.MEETING_SCHEDULED

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_VERIFY,
        "Verified calendar event against provider state",
        detail={"method": result.method, "external_id": result.observed.get("external_id")},
        workflow_id=ctx.workflow.id,
        action_id=action.id,
    )
    return StepOutcome(STEP_CONTINUE, updates={"verification": result.as_dict()}, note="verified")


def send_confirmation(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    chosen = data.get("chosen_slot") or {}
    if data.get("confirmation_skipped"):
        return StepOutcome(STEP_CONTINUE, note="no recipient to confirm with")

    if data.get("confirmation_action_id"):
        action = ctx.db.get(Action, data["confirmation_action_id"])
        if action is None:
            return StepOutcome(STEP_FAILED, error="confirmation action missing")
        if action.state == C.ACTION_AWAITING_APPROVAL:
            approval = _approval_for_action(ctx, action.id)
            return StepOutcome(
                STEP_BLOCKED, note="confirmation email needs approval", approval_id=approval.id if approval else None
            )
        if action.state != C.ACTION_SUCCEEDED:
            if action.state in (C.ACTION_VALIDATED, C.ACTION_RECOVERING, C.ACTION_PROPOSED):
                action = ctx.engine.execute(action)
            if action.state == C.ACTION_AWAITING_APPROVAL:
                approval = _approval_for_action(ctx, action.id)
                return StepOutcome(STEP_BLOCKED, note="confirmation email needs approval", approval_id=approval.id if approval else None)
            if action.state != C.ACTION_SUCCEEDED:
                # Failing to send a courtesy email must not invalidate the event.
                audit.record(
                    ctx.db,
                    ctx.user.id,
                    C.AUDIT_LEARN,
                    "Confirmation email did not send; meeting remains booked",
                    detail={"state": action.state, "error": action.error},
                    workflow_id=ctx.workflow.id,
                    severity="warning",
                )
                return StepOutcome(
                    STEP_CONTINUE,
                    updates={"confirmation_state": action.state},
                    note="confirmation not sent",
                )
        return StepOutcome(STEP_CONTINUE, updates={"confirmation_state": "sent"}, note="confirmation sent")

    person = ctx.db.get(Person, data.get("person_id")) if data.get("person_id") else None
    analysis = data.get("analysis") or {}
    meeting_signal = analysis.get("meeting") or {}
    when_human = _human_when(chosen.get("starts_at"), ctx.user.timezone)
    slack_target = slack_reply_target_from_event(ctx.event, data.get("thread_key"))

    if slack_target:
        title = meeting_signal.get("title") or meeting_signal.get("purpose") or "Meeting"
        if data.get("calendar_unavailable"):
            default_msg = (
                f"Noted {title} for {when_human}! "
                "(Google Calendar isn't connected in NightOwl yet, so no calendar invite was created.)"
            )
        else:
            default_msg = (
                f"Proposed {title} for {when_human}."
                if data.get("needs_negotiation")
                else f"Booked {title} for {when_human}."
            )
        _, slack_text = ctx.provider.compose_reply(
            channel_type="slack",
            intent="meeting_proposal" if data.get("needs_negotiation") else "meeting_confirmation",
            recipient_name=person.name if person else "there",
            user_name=ctx.user.name,
            subject=title,
            facts={
                "title": title,
                "when_human": when_human,
                "duration_minutes": meeting_signal.get("duration_minutes", 45),
                "reply_draft": default_msg,
            },
        )
        action, verdict = ctx.engine.propose(
            C.ACTION_POST_MESSAGE,
            {
                **slack_target,
                "text": slack_text,
                "is_routine_ack": True,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-confirm:{ctx.workflow.id}",
            note="meeting lifecycle: confirmation Slack message",
        )
    else:
        if not person or not person.emails:
            return StepOutcome(STEP_CONTINUE, updates={"confirmation_skipped": True}, note="no recipient")

        subject, body = ctx.provider.compose_email(
            intent="meeting_proposal" if data.get("needs_negotiation") else "meeting_confirmation",
            recipient_name=person.name,
            user_name=ctx.user.name,
            subject=meeting_signal.get("title") or "Meeting",
            facts={
                "when_human": when_human,
                "duration_minutes": meeting_signal.get("duration_minutes", 45),
                "title": meeting_signal.get("title") or "Meeting",
                "agenda": _agenda(data),
            },
        )

        action, verdict = ctx.engine.propose(
            C.ACTION_SEND_EMAIL,
            {
                "to": [person.emails[0]],
                "subject": subject,
                "body": body,
                "thread_id": data.get("thread_key"),
                "in_reply_to": data.get("message_id"),
                "is_routine_ack": True,
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"meeting-confirm:{ctx.workflow.id}",
            note="meeting lifecycle: confirmation email",
        )

    updates = {"confirmation_action_id": action.id, "email_policy": verdict.as_dict()}

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = _approval_for_action(ctx, action.id)
        return StepOutcome(
            STEP_BLOCKED,
            updates=updates,
            note="confirmation email needs approval",
            approval_id=approval.id if approval else None,
        )
    if action.state == C.ACTION_REJECTED:
        return StepOutcome(STEP_CONTINUE, updates=updates, note="email denied by policy")

    action = ctx.engine.execute(action)
    if action.state != C.ACTION_SUCCEEDED:
        return StepOutcome(STEP_CONTINUE, updates=updates, note=f"confirmation {action.state}")
    return StepOutcome(STEP_CONTINUE, updates={**updates, "confirmation_state": "sent"}, note="confirmation sent")


def prepare_briefing(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    if data.get("calendar_skipped"):
        return StepOutcome(STEP_CONTINUE, note="briefing skipped (no calendar event)")
    meeting_id = data.get("meeting_id")
    meeting = ctx.db.get(Meeting, meeting_id) if meeting_id else None
    if meeting is None:
        return StepOutcome(STEP_FAILED, error="meeting row missing before briefing")

    brief = data.get("brief") or {}
    analysis = data.get("analysis") or {}
    meeting_signal = analysis.get("meeting") or {}

    open_items = [
        f"{task['title']} ({task['status']})" for task in (brief.get("open_tasks") or [])[:4]
    ]
    pending_commitments = [
        f"{item['description']} — {item['status']}"
        for item in (brief.get("open_commitments") or [])[:4]
    ]
    context_points = [
        f"Remembered: {item['content']}" for item in (brief.get("memories") or [])[:3]
    ]
    decisions = [item["statement"] for item in (brief.get("decisions") or [])[:3]]

    meeting.agenda = _agenda(data)
    meeting.briefing = {
        "objective": meeting_signal.get("purpose") or meeting.title,
        "agenda": meeting.agenda,
        "open_items": open_items,
        "pending_commitments": pending_commitments,
        "context": context_points,
        "prior_decisions": decisions,
        "counterparty": (brief.get("person") or {}).get("name"),
        "project": (brief.get("project") or {}).get("name"),
        "prepared_at": datetime.now(timezone.utc).isoformat(),
    }

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_ANTICIPATE,
        "Prepared meeting briefing",
        detail={"meeting_id": meeting.id, "agenda_items": len(meeting.agenda)},
        workflow_id=ctx.workflow.id,
    )
    return StepOutcome(STEP_CONTINUE, note=f"{len(meeting.agenda)} agenda items")


def record_followups(ctx: StepContext) -> StepOutcome:
    data = ctx.data
    meeting_id = data.get("meeting_id")
    meeting = ctx.db.get(Meeting, meeting_id) if meeting_id else None
    project_id = data.get("project_id")

    created_task_id = None
    if meeting and meeting.starts_at:
        prep_due = _ensure_utc(meeting.starts_at) - timedelta(days=1)
        existing = ctx.db.scalar(
            select(Task).where(
                Task.user_id == ctx.user.id,
                Task.title == f"Prepare for {meeting.title}",
            )
        )
        if existing is None:
            task = Task(
                user_id=ctx.user.id,
                title=f"Prepare for {meeting.title}",
                description="Review the briefing NightOwl assembled before this meeting.",
                project_id=project_id,
                status=C.TASK_TODO,
                priority="normal",
                due_at=prep_due,
                source_kind="workflow",
                source_id=ctx.workflow.id,
            )
            ctx.db.add(task)
            ctx.db.flush()
            created_task_id = task.id

    if meeting:
        ctx.memory.write(
            layer=C.MEMORY_EPISODIC,
            kind="meeting_scheduled",
            subject=f"Meeting: {meeting.title}",
            content=(
                f"Scheduled \"{meeting.title}\" for {_human_when(_iso(meeting.starts_at), ctx.user.timezone)} "
                f"with {(data.get('brief') or {}).get('person', {}).get('name', 'a colleague')}."
            ),
            confidence=0.95,
            status=C.MEMORY_CONFIRMED,
            source_kind="workflow",
            source_id=meeting.id,
            related={"meeting_id": meeting.id, "project_id": project_id},
            tags=["meeting", "scheduled"],
        )

    from app.db.models import Conversation

    conversation_id = data.get("conversation_id")
    if conversation_id:
        conversation = ctx.db.get(Conversation, conversation_id)
        if conversation:
            conversation.state = C.CONVERSATION_RESOLVED
            conversation.last_activity_at = datetime.now(timezone.utc)
            conversation.summary = (
                f"Replied on Slack regarding {data.get('subject') or 'the meeting request'}."
                if data.get("calendar_skipped")
                else f"Meeting scheduled for {meeting.title if meeting else 'the request'}."
            )

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_LEARN,
        "Recorded meeting outcome and follow-up task",
        detail={"meeting_id": meeting_id, "task_id": created_task_id},
        workflow_id=ctx.workflow.id,
    )

    return StepOutcome(
        STEP_DONE,
        updates={"followup_task_id": created_task_id},
        note="workflow complete",
    )


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _attendee_timezones(ctx: StepContext, person: Person | None) -> list[str]:
    """Return attendee zones that differ from the user's (those constrain the slot)."""
    zones: list[str] = []
    if person and person.timezone and person.timezone != ctx.user.timezone:
        zones.append(person.timezone)
    hint = ((ctx.data.get("analysis") or {}).get("meeting") or {}).get("timezone_hint")
    if hint and hint != ctx.user.timezone and hint not in zones:
        zones.append(hint)
    return zones


def _approval_for_action(ctx: StepContext, action_id: str) -> Approval | None:
    return ctx.db.scalar(
        select(Approval).where(
            Approval.user_id == ctx.user.id,
            Approval.action_id == action_id,
            Approval.decision.is_(None),
        )
    )


def _upsert_meeting(ctx: StepContext, action: Action) -> Meeting:
    external_id = action.result.get("external_id")
    existing = ctx.db.scalar(
        select(Meeting).where(
            Meeting.user_id == ctx.user.id, Meeting.external_id == external_id
        )
    )
    payload = action.payload
    if existing:
        return existing

    person = ctx.db.get(Person, ctx.data.get("person_id")) if ctx.data.get("person_id") else None
    meeting = Meeting(
        user_id=ctx.user.id,
        title=payload.get("title", "Meeting"),
        project_id=payload.get("project_id"),
        conversation_id=ctx.data.get("conversation_id"),
        starts_at=_parse(payload.get("starts_at")),
        ends_at=_parse(payload.get("ends_at")),
        timezone=ctx.user.timezone,
        attendee_person_ids=[person.id] if person else [],
        status=C.MEETING_SCHEDULED,
        external_provider="google_calendar",
        external_id=external_id,
        verification_state="pending_verification",
    )
    ctx.db.add(meeting)
    ctx.db.flush()
    return meeting


def _event_description(title: str, brief: dict) -> str:
    project = (brief.get("project") or {}).get("name")
    lines = [f"{title}"]
    if project:
        lines.append(f"Project: {project}")
    open_tasks = brief.get("open_tasks") or []
    if open_tasks:
        lines.append("Open items:")
        lines.extend(f"- {task['title']}" for task in open_tasks[:4])
    return "\n".join(lines)


def _agenda(data: dict) -> list[str]:
    brief = data.get("brief") or {}
    analysis = data.get("analysis") or {}
    agenda: list[str] = []

    purpose = (analysis.get("meeting") or {}).get("purpose")
    if purpose:
        agenda.append(f"Align on {purpose}")

    for task in (brief.get("open_tasks") or [])[:3]:
        agenda.append(f"Status: {task['title']}")

    for commitment in (brief.get("open_commitments") or [])[:2]:
        agenda.append(f"Confirm: {commitment['description']}")

    agenda.append("Decisions and next steps")
    return agenda[:6]


def _human_when(iso_value: str | None, timezone_name: str) -> str:
    if not iso_value:
        return "the proposed time"
    from zoneinfo import ZoneInfo

    try:
        value = datetime.fromisoformat(iso_value).astimezone(ZoneInfo(timezone_name))
        return format_dt(value, "%A, %B %-d at %-I:%M %p")
    except Exception:
        return iso_value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _ensure_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
