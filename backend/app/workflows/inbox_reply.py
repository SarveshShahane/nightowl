"""Inbox reply workflow for routine confirmations and question/request replies."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.core import constants as C
from app.db.models import Action, Conversation, Decision, Message, Person, Project, Task
from app.observability import audit
from app.workflows.common import gate_action, slack_reply_target_from_event
from app.workflows.runtime import (
    STEP_CONTINUE,
    STEP_DONE,
    STEP_FAILED,
    StepContext,
    StepOutcome,
)


def gather_reply_context(ctx: StepContext) -> StepOutcome:
    """Gather conversation history, linked project tasks/decisions, and memories."""
    data = ctx.data
    analysis = data.get("analysis") or {}
    if not analysis:
        return StepOutcome(STEP_FAILED, error="inbox_reply started without an analysis")

    person = ctx.db.get(Person, data.get("person_id")) if data.get("person_id") else None
    project = ctx.db.get(Project, data.get("project_id")) if data.get("project_id") else None
    conv = ctx.db.get(Conversation, data.get("conversation_id")) if data.get("conversation_id") else None

    recent_messages = []
    if conv:
        recent_messages = [
            {"direction": m.direction, "from_person_id": m.from_person_id, "body": m.body[:280]}
            for m in ctx.db.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.sent_at.desc())
                .limit(3)
            )
        ]

    open_tasks = []
    decisions = []
    if project:
        open_tasks = [
            {"title": t.title, "status": t.status}
            for t in ctx.db.scalars(
                select(Task).where(
                    Task.user_id == ctx.user.id,
                    Task.project_id == project.id,
                    Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
                )
            )
        ][:4]
        decisions = [
            d.statement
            for d in ctx.db.scalars(
                select(Decision).where(
                    Decision.user_id == ctx.user.id,
                    Decision.project_id == project.id,
                )
            )
        ][:3]

    query_text = f"{data.get('subject') or ''} {project.name if project else ''}".strip() or "project"
    recalled = ctx.memory.recall(query_text, limit=3)

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "reply_context": {
                "recipient_name": person.name if person else "there",
                "recipient_email": (person.emails or [None])[0] if person else None,
                "project_name": project.name if project else None,
                "recent_messages": recent_messages,
                "open_tasks": open_tasks,
                "decisions": decisions,
                "memories": [item["memory"].content[:180] for item in recalled],
                "open_question": conv.open_question if conv else None,
            }
        },
        note="reply context assembled",
    )


def draft_reply(ctx: StepContext) -> StepOutcome:
    """Draft a reply grounded only in recalled workspace facts."""
    data = ctx.data
    if data.get("draft_subject") and data.get("draft_body"):
        return StepOutcome(STEP_CONTINUE, note="reply already drafted")

    analysis = data.get("analysis") or {}
    reply_ctx = data.get("reply_context") or {}
    intent = analysis.get("intent")
    is_routine_ack = intent == C.INTENT_MEETING_CONFIRM

    facts: dict[str, object] = {
        "project": reply_ctx.get("project_name"),
        "open_tasks": [t["title"] for t in (reply_ctx.get("open_tasks") or [])[:3]],
        "decisions": (reply_ctx.get("decisions") or [])[:2],
        "memories": (reply_ctx.get("memories") or [])[:2],
    }
    if ctx.event and (ctx.event.payload or {}).get("text"):
        facts["incoming_message"] = str((ctx.event.payload or {}).get("text") or "")[:300]
    if not is_routine_ack and reply_ctx.get("open_question"):
        facts["question"] = reply_ctx["open_question"]
        if reply_ctx.get("decisions"):
            facts["summary"] = (
                f"Latest decision: {reply_ctx['decisions'][0]}"
            )
        elif reply_ctx.get("open_tasks"):
            titles = ", ".join(t["title"] for t in reply_ctx["open_tasks"][:2])
            facts["summary"] = f"Currently tracking: {titles}"
        elif reply_ctx.get("memories"):
            facts["summary"] = reply_ctx["memories"][0]
    if analysis.get("reply_draft"):
        facts["reply_draft"] = analysis["reply_draft"]

    channel_type = ctx.event.source if ctx.event else "email"
    subject, body = ctx.provider.compose_reply(
        channel_type=channel_type,
        intent="routine_ack" if is_routine_ack else "question_reply",
        recipient_name=reply_ctx.get("recipient_name") or "there",
        user_name=ctx.user.name,
        subject=data.get("subject") or "Update",
        facts=facts,
    )

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "draft_subject": subject,
            "draft_body": body,
            "is_routine_ack": is_routine_ack,
        },
        note=f"drafted {'routine_ack' if is_routine_ack else 'question_reply'}",
    )


def propose_and_send_reply(ctx: StepContext) -> StepOutcome:
    """Propose the outbound email reply; block for approval unless policy auto-approves."""
    data = ctx.data
    action_id = data.get("reply_action_id")
    if action_id:
        action = ctx.db.get(Action, action_id)
        if action and action.state != C.ACTION_SUCCEEDED:
            action, gated = gate_action(ctx, action, id_key="reply_action_id", fail_on_reject=False)
            if gated is not None:
                return gated
        final_state = action.state if action else "missing"
        return StepOutcome(STEP_CONTINUE, updates={"reply_state": final_state})

    reply_ctx = data.get("reply_context") or {}
    raw_payload = ((ctx.event.payload or {}).get("raw") or {}) if ctx.event else {}
    event_source = ctx.event.source if ctx.event else "gmail"

    action_kind = C.ACTION_SEND_EMAIL
    action_payload: dict[str, object]

    slack_target = slack_reply_target_from_event(ctx.event, data.get("thread_key"))
    github_repo = raw_payload.get("repo")
    github_number = raw_payload.get("number") or raw_payload.get("issue_number")

    if event_source == "slack":
        if not slack_target:
            return StepOutcome(STEP_DONE, updates={"reply_skipped": True}, note="no slack channel or user target")
        action_kind = C.ACTION_POST_MESSAGE
        action_payload = {
            **slack_target,
            "text": data["draft_body"],
            "is_routine_ack": bool(data.get("is_routine_ack")),
        }
    elif event_source == "github" and github_repo and github_number:
        action_kind = C.ACTION_CREATE_COMMENT
        action_payload = {
            "repo": github_repo,
            "issue_number": int(github_number),
            "body": data["draft_body"],
        }
    else:
        recipient = reply_ctx.get("recipient_email")
        if not recipient and ctx.event and ctx.event.actor and "@" in ctx.event.actor and not ctx.event.actor.startswith("@"):
            recipient = ctx.event.actor.strip()
        if not recipient:
            return StepOutcome(STEP_DONE, updates={"reply_skipped": True}, note="no recipient email for reply")
        action_payload = {
            "to": [recipient],
            "subject": data["draft_subject"],
            "body": data["draft_body"],
            "thread_id": data.get("thread_key"),
            "in_reply_to": data.get("message_id"),
            "is_routine_ack": bool(data.get("is_routine_ack")),
        }

    action, verdict = ctx.engine.propose(
        action_kind,
        action_payload,
        workflow_id=ctx.workflow.id,
        idempotency_key=f"inbox-reply:{ctx.workflow.id}",
        note="inbox reply workflow",
    )

    extra = {"reply_policy": verdict.as_dict()}
    action, gated = gate_action(
        ctx,
        action,
        id_key="reply_action_id",
        extra_updates=extra,
        fail_on_reject=False,
        reject_note="reply denied by user/policy",
    )
    if gated is not None:
        return gated
    assert action is not None

    return StepOutcome(
        STEP_CONTINUE,
        updates={"reply_action_id": action.id, "reply_state": action.state, **extra},
        note=f"reply {action.state}",
    )


def record_reply_outcome(ctx: StepContext) -> StepOutcome:
    """Mark conversation resolved on sent reply and log outcome to memory & audit."""
    data = ctx.data
    reply_state = data.get("reply_state")
    conv_id = data.get("conversation_id")

    if conv_id and reply_state == C.ACTION_SUCCEEDED:
        conv = ctx.db.get(Conversation, conv_id)
        if conv:
            conv.state = C.CONVERSATION_RESOLVED
            conv.open_question = None
            conv.last_activity_at = datetime.now(timezone.utc)
            conv.summary = f"Replied: {(data.get('draft_subject') or 'thread')[:140]}"

    if reply_state == C.ACTION_SUCCEEDED:
        ctx.memory.write(
            layer=C.MEMORY_EPISODIC,
            kind="reply_sent",
            subject=f"Reply: {(data.get('draft_subject') or 'Message')[:100]}",
            content=f"Sent reply to {(data.get('reply_context') or {}).get('recipient_name', 'contact')}.",
            confidence=0.9,
            status=C.MEMORY_CONFIRMED,
            source_kind="workflow",
            source_id=ctx.workflow.id,
            related={"conversation_id": conv_id, "project_id": data.get("project_id")},
            tags=["reply", ctx.event.source if ctx.event else "email"],
        )

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_EXECUTE if reply_state == C.ACTION_SUCCEEDED else C.AUDIT_LEARN,
        f"Inbox reply workflow finished ({reply_state})",
        detail={"reply_action_id": data.get("reply_action_id"), "reply_state": reply_state},
        workflow_id=ctx.workflow.id,
    )
    return StepOutcome(STEP_DONE, note="inbox reply complete")
