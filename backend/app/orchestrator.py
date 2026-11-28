"""Central orchestrator.

One event in, one explained outcome out. This is the only place that decides
*whether* something should happen; it delegates *how* to workflows and *whether it
is allowed* to the policy engine.

The loop, in order:
  observe → understand → remember → anticipate → act (delegated) → record
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.context.resolver import resolve_conversation, resolve_person, resolve_project
from app.core import constants as C
from app.db.models import (
    Commitment,
    Conversation,
    Decision,
    Event,
    Message,
    Project,
    Task,
    User,
    Workflow,
)
from app.events.ingest import claim_next, mark_failed, mark_ignored, mark_processed
from app.intelligence.provider import ReasoningProvider, get_provider
from app.observability import audit
from app.workflows.registry import MEETING_LIFECYCLE, get_runtime

log = logging.getLogger("nightowl.orchestrator")


@dataclass
class ProcessingResult:
    event_id: str
    intent: str
    confidence: float
    summary: str
    workflow_id: str | None = None
    workflow_status: str | None = None
    created: list[str] = field(default_factory=list)
    blocked: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "intent": self.intent,
            "confidence": round(self.confidence, 2),
            "summary": self.summary,
            "workflow_id": self.workflow_id,
            "workflow_status": self.workflow_status,
            "created": self.created,
            "blocked": self.blocked,
        }


class Orchestrator:
    def __init__(self, db: Session, user: User, provider: ReasoningProvider | None = None):
        self.db = db
        self.user = user
        self.provider = provider or get_provider()
        self.runtime = get_runtime()

    # ------------------------------------------------------------------
    def process_pending(self, *, limit: int = 5) -> list[ProcessingResult]:
        results = []
        for event in claim_next(self.db, self.user.id, limit=limit):
            results.append(self.process_event(event))
        return results

    # ------------------------------------------------------------------
    def process_event(self, event: Event) -> ProcessingResult:
        if event.content_trust == "suspicious" or event.processing_status == "quarantined":
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_SECURITY,
                "Ignored content that attempted to issue instructions",
                detail={"event_id": event.id, "guard": event.guard_notes},
                severity="critical",
            )
            mark_processed(self.db, event, note="blocked: untrusted instructions")
            self.db.commit()
            return ProcessingResult(
                event_id=event.id,
                intent=C.INTENT_INJECTION_ATTEMPT,
                confidence=0.99,
                summary="Untrusted content tried to issue instructions. No action taken.",
                blocked=True,
            )

        try:
            result = self._run(event)
            self.db.commit()
            return result
        except Exception as exc:
            log.exception("event processing failed: %s", event.id)
            self.db.rollback()
            # Re-fetch after rollback; the event row still exists.
            event = self.db.get(Event, event.id)
            if event:
                mark_failed(self.db, event, error=f"{type(exc).__name__}: {exc}")
                self.db.commit()
            return ProcessingResult(
                event_id=event.id if event else "",
                intent=C.INTENT_UNKNOWN,
                confidence=0.0,
                summary=f"Processing failed: {type(exc).__name__}",
            )

    # ------------------------------------------------------------------
    def _run(self, event: Event) -> ProcessingResult:
        payload = event.payload or {}
        body = str(payload.get("text") or "")
        subject = payload.get("subject")
        sender = event.actor
        thread_key = payload.get("thread_key")

        projects = list(self.db.scalars(select(Project).where(Project.user_id == self.user.id)))
        analysis = self.provider.analyze(
            subject=subject,
            body=body,
            sender=sender,
            now=datetime.now(timezone.utc),
            timezone=self.user.timezone,
            direction="inbound",
            known_projects=[p.name for p in projects],
        )

        person = resolve_person(
            self.db, self.user, email=sender, name=(payload.get("from_name") or None)
        )
        project = resolve_project(
            self.db, self.user, text=f"{subject or ''} {body}", hint=analysis.project_hint
        )
        conversation = resolve_conversation(
            self.db,
            self.user,
            event=event,
            person=person,
            project=project,
            subject=subject,
        )
        message = self._upsert_message(event, conversation, person, analysis, subject, body)

        if project and not conversation.project_id:
            conversation.project_id = project.id

        created: list[str] = []
        created += self._record_commitments(analysis, message, project, person)
        created += self._record_tasks(analysis, message, project, person)
        created += self._record_decision(analysis, message, project)
        self._update_conversation(conversation, analysis, subject, body, event)
        self._remember(event, analysis, person, project, conversation, message)

        # ---- anticipate ---------------------------------------------
        workflow: Workflow | None = None
        if analysis.intent == C.INTENT_MEETING_REQUEST and analysis.confidence >= 0.55:
            workflow = self.runtime.start(
                self.db,
                self.user,
                kind=MEETING_LIFECYCLE,
                event=event,
                seed={
                    "analysis": analysis.as_dict(),
                    "event_id": event.id,
                    "conversation_id": conversation.id,
                    "message_id": message.id if message else None,
                    "person_id": person.id if person else None,
                    "project_id": project.id if project else None,
                    "thread_key": thread_key,
                    "subject": subject,
                },
                correlation_id=event.id,
            )
            workflow = self.runtime.run(self.db, workflow, self.user)

            if workflow.status == C.WORKFLOW_COMPLETED:
                created.append(f"workflow:{workflow.id}:completed")
            elif workflow.status == C.WORKFLOW_AWAITING_APPROVAL:
                created.append(f"approval:{workflow.id}")
            else:
                created.append(f"workflow:{workflow.id}:{workflow.status}")

            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_ANTICIPATE,
                f"Handled meeting request with workflow ({workflow.status})",
                detail={"workflow_id": workflow.id, "steps": workflow.current_step},
                workflow_id=workflow.id,
            )
        elif analysis.intent in (C.INTENT_FYI, C.INTENT_UNKNOWN) and not analysis.commitments:
            mark_ignored(self.db, event, reason="informational, no action required")
            self.db.flush()
            return ProcessingResult(
                event_id=event.id,
                intent=analysis.intent,
                confidence=analysis.confidence,
                summary="Informational only. Remembered, no action taken.",
                created=created,
            )

        summary = self._summary(analysis, workflow)
        mark_processed(self.db, event, note=summary[:500])

        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_LEARN,
            f"Processed event as {analysis.intent}",
            detail={
                "event_id": event.id,
                "confidence": analysis.confidence,
                "requires_response": analysis.requires_response,
                "commitments": len(analysis.commitments),
                "workflow_status": workflow.status if workflow else None,
            },
            workflow_id=workflow.id if workflow else None,
        )

        return ProcessingResult(
            event_id=event.id,
            intent=analysis.intent,
            confidence=analysis.confidence,
            summary=summary,
            workflow_id=workflow.id if workflow else None,
            workflow_status=workflow.status if workflow else None,
            created=created,
        )

    # ------------------------------------------------------------------
    def _upsert_message(self, event, conversation, person, analysis, subject, body) -> Message | None:
        if not event.external_id:
            return None
        existing = self.db.scalar(
            select(Message).where(
                Message.user_id == self.user.id,
                Message.source == event.source,
                Message.external_id == event.external_id,
            )
        )
        if existing:
            existing.intent = analysis.intent
            existing.confidence = analysis.confidence
            existing.entities = analysis.as_dict()
            existing.conversation_id = conversation.id
            return existing

        message = Message(
            user_id=self.user.id,
            conversation_id=conversation.id,
            source=event.source,
            external_id=event.external_id,
            from_person_id=person.id if person else None,
            direction="inbound",
            subject=subject,
            body=body,
            sent_at=event.occurred_at,
            intent=analysis.intent,
            urgency=analysis.urgency,
            requires_response=analysis.requires_response,
            confidence=analysis.confidence,
            entities=analysis.as_dict(),
        )
        self.db.add(message)
        try:
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            return None
        return message

    def _record_commitments(self, analysis, message, project, person) -> list[str]:
        created: list[str] = []
        for signal in analysis.commitments:
            if signal.confidence < 0.5:
                continue
            duplicate = self.db.scalar(
                select(Commitment).where(
                    Commitment.user_id == self.user.id,
                    Commitment.description == signal.description,
                    Commitment.status.in_(["pending", "overdue"]),
                )
            )
            if duplicate:
                continue
            commitment = Commitment(
                user_id=self.user.id,
                direction=signal.direction,
                description=signal.description,
                counterparty_person_id=person.id if person else None,
                project_id=project.id if project else None,
                deadline=signal.deadline,
                status="pending",
                confidence=signal.confidence,
                source_kind="message",
                source_id=message.id if message else None,
                verification_condition="external_confirmation",
                reminder_at=(signal.deadline - timedelta(days=1)) if signal.deadline else None,
            )
            self.db.add(commitment)
            self.db.flush()
            created.append(f"commitment:{commitment.id}")
        return created

    def _record_tasks(self, analysis, message, project, person) -> list[str]:
        created: list[str] = []
        for signal in analysis.tasks:
            if signal.owner != "user" or signal.confidence < 0.6:
                continue
            duplicate = self.db.scalar(
                select(Task).where(
                    Task.user_id == self.user.id,
                    Task.title == signal.title,
                    Task.status.in_([C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED]),
                )
            )
            if duplicate:
                continue
            task = Task(
                user_id=self.user.id,
                title=signal.title[:255],
                description=f"Detected from a message: {signal.evidence}"[:500],
                project_id=project.id if project else None,
                status=C.TASK_TODO,
                priority="high" if analysis.urgency == "high" else "normal",
                due_at=signal.due_at,
                source_kind="message",
                source_id=message.id if message else None,
            )
            self.db.add(task)
            self.db.flush()
            created.append(f"task:{task.id}")
        return created

    def _record_decision(self, analysis, message, project) -> list[str]:
        if not analysis.decision:
            return []
        decision = Decision(
            user_id=self.user.id,
            project_id=project.id if project else None,
            statement=analysis.decision,
            status="proposed",
            confidence=analysis.confidence,
            source_kind="message",
            source_id=message.id if message else None,
        )
        self.db.add(decision)
        self.db.flush()
        return [f"decision:{decision.id}"]

    def _update_conversation(self, conversation: Conversation, analysis, subject, body, event) -> None:
        conversation.last_activity_at = datetime.now(timezone.utc)
        sources = set(conversation.sources or [])
        sources.add(event.source)
        conversation.sources = sorted(sources)
        conversation.summary = (
            f"{analysis.intent.replace('_', ' ').title()}: {(subject or body)[:160]}".strip()
        )
        if analysis.requires_response:
            conversation.state = C.CONVERSATION_AWAITING_USER
            conversation.open_question = (subject or body)[:240]
        elif analysis.intent == C.INTENT_FYI:
            conversation.state = C.CONVERSATION_RESOLVED
        self.db.flush()

    def _remember(self, event, analysis, person, project, conversation, message) -> None:
        from app.intelligence.memory import MemoryService

        memory = MemoryService(self.db, self.user)
        memory.write(
            layer=C.MEMORY_EPISODIC,
            kind="message",
            subject=(analysis.as_dict().get("meeting") or {}).get("purpose")
            or (event.payload or {}).get("subject")
            or f"{event.source} message",
            content=(
                f"{analysis.intent.replace('_', ' ')} from "
                f"{person.name if person else event.actor or 'unknown'} "
                f"about {project.name if project else 'no linked project'}: "
                f"{(event.payload or {}).get('text', '')[:240]}"
            ),
            confidence=analysis.confidence,
            status=C.MEMORY_CONFIRMED if analysis.confidence >= 0.8 else C.MEMORY_INFERRED,
            source_kind="event",
            source_id=event.id,
            related={
                "conversation_id": conversation.id,
                "project_id": project.id if project else None,
                "person_id": person.id if person else None,
                "message_id": message.id if message else None,
            },
            tags=[event.source, analysis.intent],
        )

        # Prospective memory for anything the user has promised.
        for signal in analysis.commitments:
            if signal.direction != C.COMMITMENT_USER_OWES:
                continue
            due = signal.deadline.isoformat() if signal.deadline else "no explicit deadline"
            memory.write(
                layer=C.MEMORY_PROSPECTIVE,
                kind="commitment",
                subject=signal.description[:120],
                content=f"You committed to {signal.description} ({due}).",
                confidence=signal.confidence,
                status=C.MEMORY_INFERRED,
                source_kind="event",
                source_id=event.id,
                related={"project_id": project.id if project else None},
                tags=["commitment", "follow-up"],
            )

    def _summary(self, analysis, workflow) -> str:
        base = f"Understood as {analysis.intent.replace('_', ' ')} ({analysis.confidence:.0%} confidence)."
        if workflow is None:
            return base + " Recorded for context; nothing needed action."
        if workflow.status == C.WORKFLOW_COMPLETED:
            return base + " Meeting lifecycle completed and verified."
        if workflow.status == C.WORKFLOW_AWAITING_APPROVAL:
            return base + " Waiting for your approval before acting."
        if workflow.status == C.WORKFLOW_FAILED:
            return base + f" Workflow stopped: {workflow.error}."
        return base + f" Workflow is {workflow.status}."
