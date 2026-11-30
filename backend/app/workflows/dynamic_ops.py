"""Dynamic multi-domain operations workflow.

Handles general requests, task assignments, GitHub PR reviews, CI failures,
confirmed decisions, and cross-channel follow-ups dynamically through NightOwl's
ExecutionEngine, PolicyEngine, and read-after-write verification.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.core import constants as C
from app.db.models import Action, Conversation, Decision, Memory, Message, Person, Project, Task
from app.intelligence.qa import answer_workspace_question
from app.observability import audit
from app.workflows.common import gate_action, slack_reply_target_from_event
from app.workflows.runtime import (
    STEP_CONTINUE,
    STEP_DONE,
    STEP_FAILED,
    StepContext,
    StepOutcome,
)


def _channel_type(ctx: StepContext) -> str:
    return ctx.event.source if ctx.event else "email"


def _outbound_payload_for_event(
    ctx: StepContext,
    *,
    draft_subject: str,
    draft_body: str,
    recipient_email: str | None,
    explicit_kind: str | None = None,
    explicit_channel: str | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Map an intent/reply onto the appropriate provider payload."""
    data = ctx.data
    raw_payload = ((ctx.event.payload or {}).get("raw") or {}) if ctx.event else {}
    source = _channel_type(ctx)

    slack_target = slack_reply_target_from_event(ctx.event, data.get("thread_key"))
    slack_channel = explicit_channel or (slack_target["channel"] if slack_target else None)
    github_repo = raw_payload.get("repo")
    github_number = raw_payload.get("number") or raw_payload.get("issue_number")

    if explicit_kind == C.ACTION_POST_MESSAGE and slack_channel:
        base = dict(slack_target or {})
        base["channel"] = slack_channel
        if "thread_ts" not in base:
            base["thread_ts"] = raw_payload.get("root_ts") or raw_payload.get("raw_ts") or data.get("thread_key")
        base["text"] = draft_body
        return C.ACTION_POST_MESSAGE, base
    if explicit_kind == C.ACTION_APPROVE_PR and github_repo and github_number:
        return C.ACTION_APPROVE_PR, {
            "repo": github_repo,
            "issue_number": int(github_number),
            "body": draft_body,
            "merge": True,
            "merge_method": "merge",
        }
    if explicit_kind == C.ACTION_REJECT_PR and github_repo and github_number:
        return C.ACTION_REJECT_PR, {
            "repo": github_repo,
            "issue_number": int(github_number),
            "body": draft_body,
            "close": True,
        }
    if (explicit_kind == C.ACTION_CREATE_COMMENT or source == "github") and github_repo and github_number:
        return C.ACTION_CREATE_COMMENT, {
            "repo": github_repo,
            "issue_number": int(github_number),
            "body": draft_body,
        }
    if source == "slack" and not (
        explicit_kind == C.ACTION_SEND_EMAIL and explicit_channel and "@" in explicit_channel
    ):
        if slack_target or slack_channel:
            base = dict(slack_target or {})
            base["channel"] = slack_channel or base["channel"]
            if "thread_ts" not in base:
                base["thread_ts"] = raw_payload.get("root_ts") or raw_payload.get("raw_ts") or data.get("thread_key")
            base["text"] = draft_body
            return C.ACTION_POST_MESSAGE, base
        return None, {}
    if explicit_kind == C.ACTION_SEND_EMAIL and explicit_channel and "@" in explicit_channel:
        recipient_email = explicit_channel.strip()
    if recipient_email:
        return C.ACTION_SEND_EMAIL, {
            "to": [recipient_email],
            "subject": draft_subject,
            "body": draft_body,
            "thread_id": data.get("thread_key"),
            "in_reply_to": data.get("message_id"),
        }
    return None, {}


def gather_ops_context(ctx: StepContext) -> StepOutcome:
    """Collect cross-platform project, task, decision, and memory context."""
    data = ctx.data
    analysis = data.get("analysis") or {}
    if not analysis:
        return StepOutcome(STEP_FAILED, error="dynamic_ops started without analysis")

    person = ctx.db.get(Person, data.get("person_id")) if data.get("person_id") else None
    project = ctx.db.get(Project, data.get("project_id")) if data.get("project_id") else None
    conv = ctx.db.get(Conversation, data.get("conversation_id")) if data.get("conversation_id") else None

    open_tasks = []
    decisions = []
    if project:
        open_tasks = [
            t.title
            for t in ctx.db.scalars(
                select(Task).where(
                    Task.user_id == ctx.user.id,
                    Task.project_id == project.id,
                    Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
                )
            )
        ][:5]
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
    recalled = ctx.memory.recall(query_text, limit=4)

    qa_answer = None
    event_text = str(((ctx.event.payload or {}).get("text") if ctx.event else "") or "")
    if analysis.get("requires_response") and not analysis.get("reply_draft") and event_text:
        try:
            qa = answer_workspace_question(
                ctx.db,
                ctx.user,
                question=f"{data.get('subject') or ''} {event_text[:240]}".strip(),
                project_id=project.id if project else None,
            )
            if qa.get("sources"):
                qa_answer = str(qa.get("answer") or "")[:450]
        except Exception:
            qa_answer = None

    recipient_email = (person.emails or [None])[0] if person else None
    if not recipient_email and ctx.event and ctx.event.actor and "@" in ctx.event.actor and not ctx.event.actor.startswith("@"):
        recipient_email = ctx.event.actor.strip()

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "ops_context": {
                "source": _channel_type(ctx),
                "recipient_name": person.name if person else "there",
                "recipient_email": recipient_email,
                "project_name": project.name if project else None,
                "open_tasks": open_tasks,
                "decisions": decisions,
                "memories": [item["memory"].content[:200] for item in recalled],
                "qa_answer": qa_answer,
                "open_question": conv.open_question if conv else None,
            }
        },
        note="dynamic ops context gathered",
    )


def execute_internal_ops(ctx: StepContext) -> StepOutcome:
    """Autonomously create verified tasks and durable semantic memories."""
    data = ctx.data
    if data.get("internal_ops_done"):
        return StepOutcome(STEP_CONTINUE, note="internal ops already completed")

    analysis = data.get("analysis") or {}
    suggestions = list(analysis.get("suggested_actions") or [])
    task_items = list(analysis.get("tasks") or [])
    memory_notes = list(analysis.get("memory_notes") or [])

    existing_task_titles = {
        t.title.strip().lower()
        for t in ctx.db.scalars(
            select(Task).where(
                Task.user_id == ctx.user.id,
                Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
            )
        )
    }

    created_tasks: list[str] = []
    task_candidates: list[dict[str, Any]] = []
    for act in suggestions:
        if act.get("kind") == C.ACTION_CREATE_TASK and act.get("title"):
            task_candidates.append(act)
    for t in task_items:
        if t.get("owner", "user") == "user" and t.get("title"):
            task_candidates.append(
                {
                    "title": t["title"],
                    "body": t.get("evidence") or "",
                    "due_at": t.get("due_at"),
                    "priority": "high" if analysis.get("urgency") == "high" else "normal",
                }
            )

    seen_titles: set[str] = set()
    for idx, cand in enumerate(task_candidates[:3]):
        title = str(cand.get("title") or "").strip()[:255]
        key = title.lower()
        if not title or key in existing_task_titles or key in seen_titles:
            continue
        seen_titles.add(key)
        action, _ = ctx.engine.propose(
            C.ACTION_CREATE_TASK,
            {
                "title": title,
                "description": str(cand.get("body") or f"Auto-created from {_channel_type(ctx)} event")[:500],
                "project_id": data.get("project_id"),
                "priority": cand.get("priority") or ("high" if analysis.get("urgency") == "high" else "normal"),
                "due_at": cand.get("due_at"),
                "source_kind": "message",
                "source_id": data.get("message_id"),
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"dyn-task:{ctx.workflow.id}:{idx}",
            note="dynamic task capture",
        )
        if action.state == C.ACTION_VALIDATED:
            ctx.engine.execute(action)
        if action.state == C.ACTION_SUCCEEDED:
            created_tasks.append(title)
            existing_task_titles.add(key)

    existing_mem_subjects = {
        m.subject.strip().lower()
        for m in ctx.db.scalars(
            select(Memory).where(Memory.user_id == ctx.user.id, Memory.status != C.MEMORY_DELETED)
        )
    }
    mem_candidates: list[dict[str, str]] = list(memory_notes)
    for act in suggestions:
        if act.get("kind") == C.ACTION_REMEMBER and act.get("title") and act.get("body"):
            mem_candidates.append({"subject": act["title"], "content": act["body"], "kind": "fact"})

    stored_memories: list[str] = []
    for idx, note in enumerate(mem_candidates[:3]):
        subj = str(note.get("subject") or "").strip()[:200]
        content = str(note.get("content") or "").strip()[:400]
        if not subj or not content or subj.lower() in existing_mem_subjects:
            continue
        existing_mem_subjects.add(subj.lower())
        action, _ = ctx.engine.propose(
            C.ACTION_REMEMBER,
            {
                "layer": C.MEMORY_SEMANTIC,
                "kind": str(note.get("kind") or "fact"),
                "subject": subj,
                "content": content,
                "confidence": float(analysis.get("confidence") or 0.75),
                "status": C.MEMORY_CONFIRMED if analysis.get("decision") else C.MEMORY_INFERRED,
                "source_kind": "workflow",
                "source_id": ctx.workflow.id,
                "related_ids": {"project_id": data.get("project_id"), "person_id": data.get("person_id")},
                "tags": [_channel_type(ctx), "dynamic"],
            },
            workflow_id=ctx.workflow.id,
            idempotency_key=f"dyn-mem:{ctx.workflow.id}:{idx}",
            note="dynamic memory capture",
        )
        if action.state == C.ACTION_VALIDATED:
            ctx.engine.execute(action)
        if action.state == C.ACTION_SUCCEEDED:
            stored_memories.append(subj)

    return StepOutcome(
        STEP_CONTINUE,
        updates={
            "internal_ops_done": True,
            "created_tasks": created_tasks,
            "stored_memories": stored_memories,
        },
        note=f"tasks={len(created_tasks)}, memories={len(stored_memories)}",
    )


def propose_and_deliver_response(ctx: StepContext) -> StepOutcome:
    """Draft and propose an outbound reply or cross-platform update when warranted."""
    data = ctx.data
    action_id = data.get("outbound_action_id")
    if action_id:
        action = ctx.db.get(Action, action_id)
        if action and action.state != C.ACTION_SUCCEEDED:
            action, gated = gate_action(ctx, action, id_key="outbound_action_id", fail_on_reject=False)
            if gated is not None:
                return gated
        return StepOutcome(STEP_CONTINUE, updates={"outbound_state": action.state if action else "missing"})

    raw_payload = ((ctx.event.payload or {}).get("raw") or {}) if ctx.event else {}
    if raw_payload.get("direction") == "outbound" or str(raw_payload.get("state") or "").lower() in ("closed", "merged"):
        return StepOutcome(STEP_CONTINUE, updates={"outbound_skipped": True}, note="no outbound action for closed/self item")

    analysis = data.get("analysis") or {}
    suggestions = list(analysis.get("suggested_actions") or [])
    ext_suggestion = next(
        (
            a
            for a in suggestions
            if a.get("kind")
            in (
                "reply",
                C.ACTION_POST_MESSAGE,
                C.ACTION_CREATE_COMMENT,
                C.ACTION_APPROVE_PR,
                C.ACTION_REJECT_PR,
                C.ACTION_SEND_EMAIL,
            )
        ),
        None,
    )
    if not ext_suggestion and not analysis.get("requires_response"):
        return StepOutcome(STEP_CONTINUE, updates={"outbound_skipped": True}, note="internal actions only")

    ops_ctx = data.get("ops_context") or {}
    channel_type = _channel_type(ctx)
    explicit_kind = ext_suggestion.get("kind") if ext_suggestion and ext_suggestion.get("kind") != "reply" else None
    explicit_ch = (ext_suggestion or {}).get("channel")
    if (
        channel_type == "slack"
        and explicit_kind == C.ACTION_SEND_EMAIL
        and (not explicit_ch or "@" not in str(explicit_ch))
    ):
        explicit_kind = C.ACTION_POST_MESSAGE
    draft_subject, draft_body = ctx.provider.compose_reply(
        channel_type=channel_type if not explicit_kind else (
            "slack"
            if explicit_kind == C.ACTION_POST_MESSAGE
            else "github"
            if explicit_kind in (C.ACTION_CREATE_COMMENT, C.ACTION_APPROVE_PR, C.ACTION_REJECT_PR)
            else "email"
        ),
        intent="task_ack" if analysis.get("intent") == C.INTENT_TASK_ASSIGNMENT else "question_reply",
        recipient_name=ops_ctx.get("recipient_name") or "there",
        user_name=ctx.user.name,
        subject=data.get("subject") or "Update",
        facts={
            "title": (ext_suggestion or {}).get("title") or data.get("subject"),
            "reply_draft": (ext_suggestion or {}).get("body") or analysis.get("reply_draft"),
            "created_tasks": data.get("created_tasks") or [],
            "answer": ops_ctx.get("qa_answer"),
            "points": (ops_ctx.get("decisions") or [])[:2] or (ops_ctx.get("memories") or [])[:2],
        },
    )

    action_kind, payload = _outbound_payload_for_event(
        ctx,
        draft_subject=draft_subject,
        draft_body=draft_body,
        recipient_email=ops_ctx.get("recipient_email"),
        explicit_kind=explicit_kind,
        explicit_channel=(ext_suggestion or {}).get("channel"),
    )
    if not action_kind:
        return StepOutcome(STEP_CONTINUE, updates={"outbound_skipped": True}, note="no outbound target available")

    action, verdict = ctx.engine.propose(
        action_kind,
        payload,
        workflow_id=ctx.workflow.id,
        idempotency_key=f"dyn-out:{ctx.workflow.id}",
        note="dynamic operations response",
    )
    action, gated = gate_action(
        ctx,
        action,
        id_key="outbound_action_id",
        extra_updates={"draft_subject": draft_subject, "draft_body": draft_body, "outbound_policy": verdict.as_dict()},
        fail_on_reject=False,
        reject_note="outbound action rejected by user/policy",
    )
    if gated is not None:
        return gated
    assert action is not None
    return StepOutcome(
        STEP_CONTINUE,
        updates={"outbound_action_id": action.id, "outbound_state": action.state},
        note=f"outbound {action.state}",
    )


def record_ops_outcome(ctx: StepContext) -> StepOutcome:
    """Update conversation state and log completion."""
    data = ctx.data
    conv_id = data.get("conversation_id")
    out_state = data.get("outbound_state")
    created_tasks = data.get("created_tasks") or []

    if conv_id:
        conv = ctx.db.get(Conversation, conv_id)
        if conv:
            conv.last_activity_at = datetime.now(timezone.utc)
            if out_state == C.ACTION_SUCCEEDED:
                conv.state = C.CONVERSATION_RESOLVED
                conv.open_question = None
            elif created_tasks and conv.state == C.CONVERSATION_PENDING:
                conv.state = C.CONVERSATION_AWAITING_USER

    audit.record(
        ctx.db,
        ctx.user.id,
        C.AUDIT_EXECUTE if (created_tasks or out_state == C.ACTION_SUCCEEDED) else C.AUDIT_LEARN,
        f"Dynamic workflow finished (tasks={len(created_tasks)}, outbound={out_state or 'none'})",
        detail={
            "created_tasks": created_tasks,
            "stored_memories": data.get("stored_memories") or [],
            "outbound_state": out_state,
        },
        workflow_id=ctx.workflow.id,
    )
    return StepOutcome(STEP_DONE, note="dynamic ops complete")
