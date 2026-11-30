"""Response serializers.

One place that turns rows into API shapes, so the frontend never has to know
about database columns and no token or secret can leak by accident.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.security.crypto import mask_token
from app.db.models import (
    Action,
    Approval,
    AuditLog,
    Commitment,
    Conversation,
    Decision,
    Event,
    Integration,
    Meeting,
    Memory,
    Message,
    Person,
    Project,
    Task,
    User,
    Workflow,
)
from app.integrations.base import PROVIDER_CAPABILITIES, PROVIDER_LABELS


def dt(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class Lookups:
    """Per-request name maps to avoid N+1 serialization queries."""

    def __init__(self, db: Session, user: User):
        self.people = {p.id: p for p in db.scalars(select(Person).where(Person.user_id == user.id))}
        self.projects = {p.id: p for p in db.scalars(select(Project).where(Project.user_id == user.id))}
        self.github_prs_by_thread: dict[str, dict[str, Any]] = {}
        self.github_prs_by_ext: dict[str, dict[str, Any]] = {}
        for ev in db.scalars(
            select(Event)
            .where(Event.user_id == user.id, Event.source == "github")
            .order_by(Event.occurred_at.asc())
        ):
            raw = (ev.payload or {}).get("raw") or {}
            repo = str(raw.get("repo") or "").strip()
            number = raw.get("number") or raw.get("issue_number")
            html_url = str(raw.get("html_url") or "")
            if not repo or not number:
                continue
            is_pr = (
                ev.type in (
                    "github.pull_request",
                    "github.pull_request_review",
                    "github.pull_request_review_comment",
                )
                or "/pull/" in html_url.lower()
                or "/pulls/" in html_url.lower()
                or ":pr:" in str(ev.external_id or "")
            )
            if not is_pr:
                continue
            info = {
                "repo": repo,
                "number": int(number),
                "state": str(raw.get("state") or "open").lower(),
                "html_url": html_url or f"https://github.com/{repo}/pull/{int(number)}",
            }
            self.github_prs_by_thread[f"github:{repo}#{int(number)}"] = info
            if ev.external_id:
                self.github_prs_by_ext[str(ev.external_id)] = info
        for act in db.scalars(
            select(Action)
            .where(
                Action.user_id == user.id,
                Action.kind.in_((C.ACTION_APPROVE_PR, C.ACTION_REJECT_PR)),
                Action.state == C.ACTION_SUCCEEDED,
            )
            .order_by(Action.executed_at.asc(), Action.proposed_at.asc())
        ):
            p = act.payload or {}
            repo = str(p.get("repo") or "").strip()
            num = p.get("issue_number") or p.get("number")
            if not repo or not num:
                continue
            key = f"github:{repo}#{int(num)}"
            existing = dict(
                self.github_prs_by_thread.get(key)
                or {
                    "repo": repo,
                    "number": int(num),
                    "html_url": f"https://github.com/{repo}/pull/{int(num)}",
                }
            )
            if act.kind == C.ACTION_APPROVE_PR:
                existing["state"] = "merged" if p.get("merge", True) else "approved"
            else:
                existing["state"] = "closed" if p.get("close", True) else "changes_requested"
            self.github_prs_by_thread[key] = existing

        self.slack_targets_by_thread: dict[str, dict[str, Any]] = {}
        self.slack_targets_by_ext: dict[str, dict[str, Any]] = {}
        for ev in db.scalars(
            select(Event)
            .where(Event.user_id == user.id, Event.source == "slack")
            .order_by(Event.occurred_at.asc())
        ):
            ev_payload = ev.payload or {}
            raw = ev_payload.get("raw") or {}
            cid = str(raw.get("channel_id") or raw.get("channel") or "").strip()
            uid = str(raw.get("slack_user_id") or "").strip() or None
            if not cid and not uid:
                continue
            tk = str(
                ev_payload.get("thread_key")
                or raw.get("thread_ts")
                or (f"slack:{cid}:{raw.get('root_ts') or raw.get('raw_ts')}" if cid else "")
            )
            info = {
                "channel_id": cid or uid,
                "channel_label": str(raw.get("channel") or ev_payload.get("subject") or cid),
                "slack_user_id": uid,
                "thread_ts": raw.get("root_ts") or raw.get("raw_ts") or (tk or None),
                "via_bot": bool(raw.get("via_bot")) if raw.get("via_bot") is not None else None,
            }
            if tk:
                self.slack_targets_by_thread[tk] = info
            if ev.external_id:
                self.slack_targets_by_ext[str(ev.external_id)] = info

    def person(self, person_id: str | None) -> dict[str, Any] | None:
        person = self.people.get(person_id or "")
        if not person:
            return None
        return {
            "id": person.id,
            "name": person.name,
            "email": (person.emails or [None])[0],
            "org": person.org,
            "relationship": person.relationship,
            "timezone": person.timezone,
        }

    def project(self, project_id: str | None) -> dict[str, Any] | None:
        project = self.projects.get(project_id or "")
        if not project:
            return None
        return {
            "id": project.id,
            "name": project.name,
            "status": project.status,
            "deadline": dt(project.deadline),
            "sensitivity": project.sensitivity,
        }

    def github_pr(self, conversation: Conversation, messages: list[Message]) -> dict[str, Any] | None:
        for tk in conversation.thread_keys or []:
            if tk in self.github_prs_by_thread:
                return dict(self.github_prs_by_thread[tk])
        for m in messages:
            if m.source == "github" and m.external_id in self.github_prs_by_ext:
                return dict(self.github_prs_by_ext[m.external_id])
        return None

    def slack_target(self, conversation: Conversation, messages: list[Message]) -> dict[str, Any] | None:
        for tk in reversed(conversation.thread_keys or []):
            if tk in self.slack_targets_by_thread:
                return dict(self.slack_targets_by_thread[tk])
        for m in reversed(messages):
            if m.source == "slack" and m.external_id in self.slack_targets_by_ext:
                return dict(self.slack_targets_by_ext[m.external_id])
        if "slack" in (conversation.sources or []):
            for tk in reversed(conversation.thread_keys or []):
                if str(tk).startswith("slack:"):
                    parts = str(tk).split(":")
                    if len(parts) >= 2 and parts[1]:
                        return {
                            "channel_id": parts[1],
                            "channel_label": conversation.subject,
                            "slack_user_id": None,
                            "thread_ts": parts[2] if len(parts) >= 3 else None,
                            "via_bot": None,
                        }
        return None

    def person_name(self, person_id: str | None) -> str | None:
        person = self.people.get(person_id or "")
        return person.name if person else None

    def project_name(self, project_id: str | None) -> str | None:
        project = self.projects.get(project_id or "")
        return project.name if project else None


def user_out(user: User) -> dict[str, Any]:
    from app.core.control import kill_switch_active

    policies = dict(user.policies or {})
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "timezone": user.timezone,
        "working_hours": {"start": user.working_hours_start, "end": user.working_hours_end},
        "policies": policies,
        "kill_switch": kill_switch_active(user),
    }


def integration_out(integration: Integration) -> dict[str, Any]:
    return {
        "id": integration.id,
        "provider": integration.provider,
        "label": PROVIDER_LABELS.get(integration.provider, integration.provider.title()),
        "account": integration.account_email,
        "status": integration.status,
        "mode": integration.mode,
        "scopes": integration.scopes,
        "capabilities": sorted(PROVIDER_CAPABILITIES.get(integration.provider, set())),
        "last_sync_at": dt(integration.last_sync_at),
        "health_note": integration.health_note,
        "token_reference": mask_token(integration.encrypted_refresh_token),
    }


def message_out(message: Message, lookups: Lookups) -> dict[str, Any]:
    return {
        "id": message.id,
        "source": message.source,
        "direction": message.direction,
        "subject": message.subject,
        "body": message.body,
        "from": lookups.person(message.from_person_id),
        "sent_at": dt(message.sent_at),
        "intent": message.intent,
        "urgency": message.urgency,
        "requires_response": message.requires_response,
        "confidence": message.confidence,
        "entities": message.entities,
    }


def conversation_out(conversation: Conversation, messages: list[Message], lookups: Lookups) -> dict[str, Any]:
    return {
        "id": conversation.id,
        "subject": conversation.subject,
        "state": conversation.state,
        "sources": conversation.sources,
        "summary": conversation.summary,
        "open_question": conversation.open_question,
        "last_activity_at": dt(conversation.last_activity_at),
        "project": lookups.project(conversation.project_id),
        "github_pr": lookups.github_pr(conversation, messages),
        "slack_target": lookups.slack_target(conversation, messages),
        "participants": [lookups.person(pid) for pid in (conversation.participant_ids or [])],
        "messages": [message_out(m, lookups) for m in messages],
    }


def event_out(event: Event) -> dict[str, Any]:
    return {
        "id": event.id,
        "source": event.source,
        "type": event.type,
        "actor": event.actor,
        "occurred_at": dt(event.occurred_at),
        "processing_status": event.processing_status,
        "content_trust": event.content_trust,
        "guard_notes": event.guard_notes,
        "attempts": event.attempts,
        "error": event.error,
        "payload": {
            "subject": (event.payload or {}).get("subject"),
            "text": (event.payload or {}).get("text"),
        },
    }


def action_out(action: Action) -> dict[str, Any]:
    return {
        "id": action.id,
        "kind": action.kind,
        "state": action.state,
        "risk": action.risk,
        "autonomy": action.autonomy,
        "workflow_id": action.workflow_id,
        "payload": action.payload,
        "attempts": action.attempts,
        "max_attempts": action.max_attempts,
        "policy_reasons": action.policy_reasons,
        "result": action.result,
        "verification": action.verification,
        "error": action.error,
        "proposed_at": dt(action.proposed_at),
        "executed_at": dt(action.executed_at),
        "verified_at": dt(action.verified_at),
    }


def approval_out(approval: Approval, action: Action | None) -> dict[str, Any]:
    return {
        "id": approval.id,
        "summary": approval.summary,
        "rationale": approval.rationale,
        "risk": approval.risk,
        "decision": approval.decision,
        "note": approval.note,
        "requested_at": dt(approval.requested_at),
        "decided_at": dt(approval.decided_at),
        "action": action_out(action) if action else None,
    }


def meeting_out(meeting: Meeting, lookups: Lookups) -> dict[str, Any]:
    return {
        "id": meeting.id,
        "title": meeting.title,
        "starts_at": dt(meeting.starts_at),
        "ends_at": dt(meeting.ends_at),
        "timezone": meeting.timezone,
        "status": meeting.status,
        "verification_state": meeting.verification_state,
        "external_provider": meeting.external_provider,
        "agenda": meeting.agenda,
        "briefing": meeting.briefing,
        "project": lookups.project(meeting.project_id),
        "attendees": [lookups.person(pid) for pid in (meeting.attendee_person_ids or [])],
    }


def task_out(task: Task, lookups: Lookups) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "priority": task.priority,
        "due_at": dt(task.due_at),
        "blocked_by": task.blocked_by or [],
        "project": lookups.project(task.project_id),
        "owner": lookups.person(task.owner_person_id),
        "source_kind": task.source_kind,
        "created_at": dt(task.created_at),
    }


def commitment_out(commitment: Commitment, lookups: Lookups) -> dict[str, Any]:
    return {
        "id": commitment.id,
        "direction": commitment.direction,
        "description": commitment.description,
        "status": commitment.status,
        "deadline": dt(commitment.deadline),
        "confidence": commitment.confidence,
        "verification_condition": commitment.verification_condition,
        "counterparty": lookups.person(commitment.counterparty_person_id),
        "project": lookups.project(commitment.project_id),
        "source_kind": commitment.source_kind,
        "created_at": dt(commitment.created_at),
    }


def decision_out(decision: Decision, lookups: Lookups) -> dict[str, Any]:
    return {
        "id": decision.id,
        "statement": decision.statement,
        "status": decision.status,
        "confidence": decision.confidence,
        "project": lookups.project(decision.project_id),
        "decided_at": dt(decision.decided_at),
        "created_at": dt(decision.created_at),
    }


def memory_out(memory: Memory, lookups: Lookups) -> dict[str, Any]:
    related = memory.related_ids or {}
    return {
        "id": memory.id,
        "layer": memory.layer,
        "kind": memory.kind,
        "subject": memory.subject,
        "content": memory.content,
        "confidence": memory.confidence,
        "status": memory.status,
        "source": {
            "kind": memory.source_kind,
            "id": memory.source_id,
        },
        "related": {
            "project": lookups.project(related.get("project_id")),
            "person": lookups.person(related.get("person_id")),
        },
        "tags": memory.tags or [],
        "last_verified_at": dt(memory.last_verified_at),
        "valid_until": dt(memory.valid_until),
        "created_at": dt(memory.created_at),
        "updated_at": dt(memory.updated_at),
    }


def workflow_out(workflow: Workflow) -> dict[str, Any]:
    return {
        "id": workflow.id,
        "kind": workflow.kind,
        "status": workflow.status,
        "current_step": workflow.current_step,
        "steps": workflow.steps,
        "context": _public_context(workflow.context or {}),
        "attempts": workflow.attempts,
        "llm_calls": workflow.llm_calls,
        "checkpoint_at": dt(workflow.checkpoint_at),
        "waiting_until": dt(workflow.waiting_until),
        "event_id": workflow.event_id,
        "error": workflow.error,
        "created_at": dt(workflow.created_at),
        "updated_at": dt(workflow.updated_at),
    }


def _public_context(context: dict[str, Any]) -> dict[str, Any]:
    """Trim internals but keep the decision-relevant parts visible."""
    keep = (
        "analysis",
        "brief",
        "slots",
        "chosen_slot",
        "calendar_policy",
        "email_policy",
        "verification",
        "meeting_id",
        "event_action_id",
        "confirmation_action_id",
        "confirmation_state",
    )
    return {key: context.get(key) for key in keep if key in context}


def audit_out(entry: AuditLog) -> dict[str, Any]:
    return {
        "id": entry.id,
        "at": dt(entry.at),
        "actor": entry.actor,
        "category": entry.category,
        "summary": entry.summary,
        "detail": entry.detail,
        "severity": entry.severity,
        "workflow_id": entry.workflow_id,
        "action_id": entry.action_id,
    }


def overview_controls(db: Session, user: User) -> dict[str, Any]:
    from app.core.control import kill_switch_active

    pending = db.scalar(
        select(Approval).where(Approval.user_id == user.id, Approval.decision.is_(None))
    )
    connected = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id, Integration.status == C.INTEGRATION_CONNECTED
        )
    )
    return {
        "autonomous_execution": not kill_switch_active(user, db),
        "kill_switch": kill_switch_active(user, db),
        "pending_approvals": 1 if pending else 0,
        "connected_integrations": 1 if connected else 0,
    }
