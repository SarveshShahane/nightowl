"""Durable workflow runtime.

Execution model:
  * Workflow state lives in the database (`Workflow.steps`, `Workflow.context`).
  * Each step is checkpointed *before* it runs and after it finishes, so a crash
    resumes from the first unfinished step rather than from the beginning.
  * Steps are idempotent: they read what is already in `context` and skip work
    that has already happened. Combined with unique action idempotency keys, a
    resumed workflow cannot duplicate an external effect.
  * A step that needs a human returns `blocked`; the workflow parks in
    `awaiting_approval` and is resumed by the approval decision, not a timer.
  * The kill switch is checked between every step and refuses to start the next
    external effect.

The `WorkflowRuntime` protocol exists so the database runtime can be swapped for
Temporal (see docs/architecture/workflow-execution.md) without touching the
workflow definitions.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.config.settings import settings
from app.core.control import kill_switch_active
from app.core.security.circuit_breaker import evaluate_circuit_breakers
from app.db.models import Action, Approval, Event, User, Workflow
from app.execution.engine import ExecutionEngine
from app.intelligence.memory import MemoryService
from app.intelligence.provider import CallBudget, ReasoningProvider, get_provider
from app.observability import audit

log = logging.getLogger("nightowl.workflow")

STEP_CONTINUE = "continue"
STEP_BLOCKED = "blocked"
STEP_WAITING = "waiting"
STEP_DONE = "done"
STEP_FAILED = "failed"


@dataclass
class StepOutcome:
    status: str = STEP_CONTINUE
    updates: dict[str, Any] = field(default_factory=dict)
    note: str | None = None
    approval_id: str | None = None
    waiting_until: datetime | None = None
    error: str | None = None


@dataclass
class StepContext:
    db: Session
    user: User
    workflow: Workflow
    event: Event | None
    engine: ExecutionEngine
    memory: MemoryService
    provider: ReasoningProvider
    budget: CallBudget
    data: dict[str, Any]

    def save(self) -> None:
        self.workflow.context = self.data
        self.workflow.updated_at = datetime.now(timezone.utc)


StepHandler = Callable[[StepContext], StepOutcome]


@dataclass
class WorkflowDefinition:
    kind: str
    steps: list[tuple[str, StepHandler]]


class WorkflowRuntime(Protocol):
    def run(self, db: Session, workflow: Workflow, user: User, *, max_steps: int | None = None) -> Workflow: ...


class DbWorkflowRuntime:
    """Database-backed durable runtime. Default implementation."""

    def __init__(self, definitions: dict[str, WorkflowDefinition]):
        self.definitions = definitions

    # ------------------------------------------------------------------
    def start(
        self,
        db: Session,
        user: User,
        *,
        kind: str,
        event: Event | None,
        seed: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> Workflow:
        definition = self.definitions[kind]
        workflow = Workflow(
            user_id=user.id,
            kind=kind,
            status=C.WORKFLOW_RUNNING,
            steps=[
                {"name": name, "status": "pending", "attempts": 0}
                for name, _handler in definition.steps
            ],
            context=seed or {},
            event_id=event.id if event else None,
            correlation_id=correlation_id,
            checkpoint_at=datetime.now(timezone.utc),
        )
        db.add(workflow)
        db.flush()
        audit.record(
            db,
            user.id,
            C.AUDIT_ANTICIPATE,
            f"Started workflow: {kind}",
            detail={"workflow_id": workflow.id, "event_id": workflow.event_id},
            workflow_id=workflow.id,
        )
        return workflow

    # ------------------------------------------------------------------
    def run(self, db: Session, workflow: Workflow, user: User, *, max_steps: int | None = None) -> Workflow:
        definition = self.definitions.get(workflow.kind)
        if definition is None:
            workflow.status = C.WORKFLOW_FAILED
            workflow.error = f"unknown workflow kind {workflow.kind}"
            db.flush()
            return workflow

        handlers = dict(definition.steps)
        budget = CallBudget(settings.llm_max_calls_per_workflow)
        provider = get_provider(budget, user_id=user.id)

        engine = ExecutionEngine(db, user)
        memory = MemoryService(db, user)
        event = db.get(Event, workflow.event_id) if workflow.event_id else None

        steps = list(workflow.steps or [])
        if not steps:
            steps = [{"name": name, "status": "pending", "attempts": 0} for name in handlers]
            workflow.steps = steps

        limit = max_steps or settings.workflow_max_steps
        executed = 0

        while executed < limit:
            # Kill switch: stop before the next external effect, always.
            if kill_switch_active(user, db):
                self._cancel(db, workflow, user, reason="kill switch active")
                return workflow

            index = next(
                (i for i, step in enumerate(steps) if step.get("status") in ("pending", "running")),
                None,
            )
            if index is None:
                workflow.status = C.WORKFLOW_COMPLETED
                workflow.current_step = None
                workflow.error = None
                db.flush()
                audit.record(
                    db,
                    user.id,
                    C.AUDIT_LEARN,
                    f"Workflow completed: {workflow.kind}",
                    detail={"workflow_id": workflow.id, "model_calls": budget.used},
                    workflow_id=workflow.id,
                )
                return workflow

            step = steps[index]
            name = step["name"]
            handler = handlers.get(name)
            if handler is None:
                workflow.status = C.WORKFLOW_FAILED
                workflow.error = f"missing handler for step {name}"
                db.flush()
                evaluate_circuit_breakers(db, user, trigger="workflow_failed")
                return workflow

            step["status"] = "running"
            step["attempts"] = int(step.get("attempts", 0)) + 1
            step["started_at"] = _now_iso()
            steps[index] = dict(step)
            workflow.current_step = name
            workflow.checkpoint_at = datetime.now(timezone.utc)
            workflow.llm_calls = budget.used
            workflow.steps = [dict(item) for item in steps]
            flag_modified(workflow, "steps")
            db.flush()
            db.commit()  # checkpoint: a crash from here resumes at this step

            if kill_switch_active(user, db):
                self._cancel(db, workflow, user, reason="kill switch active")
                db.commit()
                return workflow

            ctx = StepContext(
                db=db,
                user=user,
                workflow=workflow,
                event=event,
                engine=engine,
                memory=memory,
                provider=provider,
                budget=budget,
                data=dict(workflow.context or {}),
            )

            step_started = time.monotonic()
            try:
                outcome = handler(ctx)
            except Exception as exc:  # a broken step must not wedge the workflow
                log.exception("workflow step failed: %s/%s", workflow.kind, name)
                outcome = StepOutcome(
                    status=STEP_FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
            elapsed = time.monotonic() - step_started
            if elapsed > settings.workflow_step_timeout_seconds and outcome.status != STEP_FAILED:
                outcome = StepOutcome(
                    status=STEP_FAILED,
                    error=f"step {name} timed out after {elapsed:.1f}s",
                )

            executed += 1

            # Merge context and persist the step result.
            merged = dict(workflow.context or {})
            merged.update(outcome.updates or {})
            merged.setdefault("_steps_completed", [])
            if outcome.status in (STEP_CONTINUE, STEP_DONE):
                merged["_steps_completed"] = list(merged["_steps_completed"]) + [name]

            workflow.context = merged
            workflow.llm_calls = budget.used
            step["finished_at"] = _now_iso()
            step["note"] = outcome.note
            step["status"] = {
                STEP_CONTINUE: "done",
                STEP_DONE: "done",
                STEP_BLOCKED: "pending",
                STEP_WAITING: "pending",
                STEP_FAILED: "failed",
            }[outcome.status]
            steps[index] = dict(step)
            # JSON columns are mutated in place here; assign a fresh list and flag
            # it, otherwise SQLAlchemy has no change to detect and the checkpoint
            # silently does not persist.
            workflow.steps = [dict(item) for item in steps]
            workflow.checkpoint_at = datetime.now(timezone.utc)
            flag_modified(workflow, "steps")
            flag_modified(workflow, "context")

            if kill_switch_active(user, db):
                self._cancel(db, workflow, user, reason="kill switch active")
                db.commit()
                return workflow

            if outcome.status == STEP_BLOCKED:
                workflow.status = C.WORKFLOW_AWAITING_APPROVAL
                workflow.error = None
                db.flush()
                db.commit()
                return workflow

            if outcome.status == STEP_WAITING:
                workflow.status = C.WORKFLOW_WAITING
                workflow.waiting_until = outcome.waiting_until
                db.flush()
                db.commit()
                return workflow

            if outcome.status == STEP_FAILED:
                workflow.status = C.WORKFLOW_FAILED
                workflow.error = outcome.error or outcome.note
                db.flush()
                audit.record(
                    db,
                    user.id,
                    C.AUDIT_LEARN,
                    f"Workflow failed at {name}",
                    detail={"workflow_id": workflow.id, "error": workflow.error},
                    workflow_id=workflow.id,
                    severity="error",
                )
                evaluate_circuit_breakers(db, user, trigger="workflow_failed")
                db.commit()
                return workflow

            db.flush()

            if outcome.status == STEP_DONE:
                # Step asked to finish early (nothing to do, or work already complete).
                workflow.status = C.WORKFLOW_COMPLETED
                workflow.current_step = None
                db.flush()
                db.commit()
                return workflow

            db.commit()

        workflow.status = C.WORKFLOW_FAILED
        workflow.error = f"step budget exhausted ({limit}); possible loop"
        db.flush()
        audit.record(
            db,
            user.id,
            C.AUDIT_LEARN,
            "Workflow stopped: loop protection",
            detail={"workflow_id": workflow.id, "limit": limit},
            workflow_id=workflow.id,
            severity="error",
        )
        evaluate_circuit_breakers(db, user, trigger="workflow_loop")
        return workflow

    # ------------------------------------------------------------------
    def _cancel(self, db: Session, workflow: Workflow, user: User, *, reason: str) -> None:
        workflow.status = C.WORKFLOW_CANCELLED
        workflow.error = reason
        now = datetime.now(timezone.utc)
        cancelled = 0
        for action in db.query(Action).filter(
            Action.workflow_id == workflow.id,
            Action.state.notin_(list(C.TERMINAL_ACTION_STATES)),
        ):
            action.state = C.ACTION_CANCELLED
            action.error = reason
            cancelled += 1
        for approval in db.query(Approval).filter(
            Approval.workflow_id == workflow.id,
            Approval.decision.is_(None),
        ):
            approval.decision = "cancelled"
            approval.decided_by = "kill_switch"
            approval.decided_at = now
            approval.note = reason
        db.flush()
        audit.record(
            db,
            user.id,
            C.AUDIT_SECURITY,
            "Workflow cancelled by kill switch",
            detail={"workflow_id": workflow.id, "actions_cancelled": cancelled},
            workflow_id=workflow.id,
            severity="critical",
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
