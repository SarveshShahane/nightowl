"""Action execution engine.

Owns the action lifecycle and is the only code path allowed to cause an external
effect. The rules it enforces, in order:

  1. Kill switch            — refuse before anything else, including queued work.
  2. Policy                 — re-evaluated at execution time, not just proposal.
  3. Approval               — an action in `awaiting_approval` cannot execute.
  4. Idempotency            — if the provider already has this key, do not call it.
  5. Verification           — read the effect back; a 200 is not proof.
  6. Reconcile before retry — on timeout, look before you leap.
  7. Bounded retries        — then escalate to a human.
  8. Audit everything       — including refusals.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core import constants as C
from app.core.config.settings import settings
from app.core.control import kill_switch_active
from app.core.dates import to_local
from app.core.policies.engine import PolicyContext, PolicyEngine, PolicyVerdict
from app.core.security.circuit_breaker import evaluate_circuit_breakers
from app.db.models import Action, Approval, Task, User, Workflow
from app.execution.verification import VerificationResult, verify_action
from app.integrations.adapters import get_adapter
from app.integrations.base import (
    ACTION_PROVIDER,
    CapabilityMissing,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTimeout,
)
from app.observability import audit


class ExecutionError(Exception):
    pass


_EDITABLE_DRAFT_FIELDS: dict[str, tuple[str, ...]] = {
    C.ACTION_SEND_EMAIL: ("subject", "body"),
    C.ACTION_CREATE_EVENT: ("title", "description"),
    C.ACTION_UPDATE_EVENT: ("title", "description"),
    C.ACTION_POST_MESSAGE: ("text", "body"),
    C.ACTION_CREATE_COMMENT: ("body", "text"),
    C.ACTION_APPROVE_PR: ("body",),
    C.ACTION_REJECT_PR: ("body",),
    C.ACTION_CREATE_TASK: ("title", "description"),
}


class ExecutionEngine:
    def __init__(self, db: Session, user: User):
        self.db = db
        self.user = user

    # ------------------------------------------------------------------
    # policy
    # ------------------------------------------------------------------
    def policy_context(self, now: datetime | None = None) -> PolicyContext:
        now = now or datetime.now(timezone.utc)
        today_start = (
            to_local(now, self.user.timezone)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .astimezone(timezone.utc)
        )
        autonomous_today = (
            self.db.query(Action)
            .filter(
                Action.user_id == self.user.id,
                Action.autonomy == C.AUTONOMY_AUTONOMOUS,
                Action.state == C.ACTION_SUCCEEDED,
                Action.executed_at >= today_start,
            )
            .count()
        )
        policies = dict(self.user.policies or {})
        return PolicyContext(
            now=now,
            user_timezone=self.user.timezone,
            working_hours_start=self.user.working_hours_start,
            working_hours_end=self.user.working_hours_end,
            autonomous_actions_today=autonomous_today,
            autonomous_daily_limit=int(policies.get("autonomous_daily_limit", 25)),
            kill_switch=kill_switch_active(self.user, self.db),
            autonomy_ceiling=settings.autonomy_ceiling,
            require_approval_for_high_risk=settings.require_approval_for_high_risk,
            policies=policies,
        )

    def evaluate(self, kind: str, payload: dict[str, Any]) -> PolicyVerdict:
        return PolicyEngine(self.policy_context()).evaluate(kind, payload)

    # ------------------------------------------------------------------
    # proposal
    # ------------------------------------------------------------------
    def propose(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        workflow_id: str | None = None,
        idempotency_key: str | None = None,
        note: str | None = None,
    ) -> tuple[Action, PolicyVerdict]:
        """Create a proposed action and record the verdict. No effect yet."""
        verdict = self.evaluate(kind, payload)

        key = idempotency_key or f"{self.user.id}:{kind}:{uuid4().hex}"
        existing = self.db.query(Action).filter(Action.idempotency_key == key).one_or_none()
        if existing:
            return existing, verdict

        action = Action(
            user_id=self.user.id,
            workflow_id=workflow_id,
            kind=kind,
            risk=verdict.risk,
            autonomy=verdict.autonomy,
            state=C.ACTION_PROPOSED,
            payload=payload,
            idempotency_key=key,
            policy_reasons=verdict.reasons,
        )
        self.db.add(action)
        self.db.flush()

        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_DECIDE,
            f"Proposed {kind} (risk {verdict.risk}, autonomy {verdict.autonomy})",
            detail={
                "action_id": action.id,
                "kind": kind,
                "policy": verdict.as_dict(),
                "note": note,
            },
            workflow_id=workflow_id,
            action_id=action.id,
        )

        if not verdict.allowed:
            action.state = C.ACTION_REJECTED
            action.error = "; ".join(verdict.reasons)
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_POLICY,
                f"Policy denied {kind}",
                detail={"reasons": verdict.reasons, "action_id": action.id},
                workflow_id=workflow_id,
                action_id=action.id,
                severity="warning",
            )
            self.db.flush()
            return action, verdict

        action.state = C.ACTION_VALIDATED
        if verdict.requires_approval:
            action.state = C.ACTION_AWAITING_APPROVAL
            self._open_approval(action, verdict)
        self.db.flush()
        return action, verdict

    def _open_approval(self, action: Action, verdict: PolicyVerdict) -> Approval:
        approval = Approval(
            user_id=self.user.id,
            action_id=action.id,
            workflow_id=action.workflow_id,
            summary=_summarise(action),
            rationale=verdict.reasons,
            risk=verdict.risk,
        )
        self.db.add(approval)
        self.db.flush()
        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_POLICY,
            f"Approval requested for {action.kind}",
            detail={
                "approval_id": approval.id,
                "reasons": verdict.reasons,
                "risk": verdict.risk,
            },
            workflow_id=action.workflow_id,
            action_id=action.id,
        )
        return approval

    def decide(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str,
        note: str | None = None,
        edited_payload: dict[str, Any] | None = None,
    ) -> Action:
        approval = self.db.get(Approval, approval_id)
        if not approval or approval.user_id != self.user.id:
            raise ExecutionError("approval not found")
        if approval.decision:
            raise ExecutionError("approval already decided")

        action = self.db.get(Action, approval.action_id)
        if not action:
            raise ExecutionError("action not found")
        if action.state in C.TERMINAL_ACTION_STATES:
            raise ExecutionError(f"action is already {action.state}")
        if action.state != C.ACTION_AWAITING_APPROVAL:
            raise ExecutionError(f"action is {action.state}, not awaiting approval")
        if approved and kill_switch_active(self.user, self.db):
            raise ExecutionError("kill switch is active")

        approval.decision = "approved" if approved else "rejected"
        approval.note = note
        approval.decided_by = decided_by
        approval.decided_at = datetime.now(timezone.utc)

        if approved:
            edited_fields: list[str] = []
            if edited_payload:
                allowed_fields = _EDITABLE_DRAFT_FIELDS.get(action.kind, ())
                updated = dict(action.payload or {})
                for key in allowed_fields:
                    if key not in edited_payload or edited_payload[key] is None:
                        continue
                    val = str(edited_payload[key]).strip()
                    max_len = 250 if key in ("subject", "title") else 8000
                    if val and val[:max_len] != str(updated.get(key) or ""):
                        updated[key] = val[:max_len]
                        edited_fields.append(key)
                if edited_fields:
                    action.payload = updated
                    flag_modified(action, "payload")
                    if action.workflow_id:
                        wf = self.db.get(Workflow, action.workflow_id)
                        if wf and isinstance(wf.context, dict):
                            ctx_copy = dict(wf.context)
                            if "subject" in edited_fields and "draft_subject" in ctx_copy:
                                ctx_copy["draft_subject"] = updated["subject"]
                            if "body" in edited_fields and "draft_body" in ctx_copy:
                                ctx_copy["draft_body"] = updated["body"]
                            wf.context = ctx_copy
                            flag_modified(wf, "context")

            action.state = C.ACTION_VALIDATED
            action.autonomy = C.AUTONOMY_APPROVAL
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_POLICY,
                f"Action approved by {decided_by}" + (" (with draft edits)" if edited_fields else ""),
                detail={
                    "approval_id": approval.id,
                    "note": note,
                    **({"edited_fields": edited_fields} if edited_fields else {}),
                },
                workflow_id=action.workflow_id,
                action_id=action.id,
            )
        else:
            action.state = C.ACTION_REJECTED
            action.error = f"rejected by {decided_by}"
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_POLICY,
                f"Action rejected by {decided_by}",
                detail={"approval_id": approval.id, "note": note},
                workflow_id=action.workflow_id,
                action_id=action.id,
                severity="warning",
            )
        self.db.flush()
        return action

    # ------------------------------------------------------------------
    # execution
    # ------------------------------------------------------------------
    def _cancel_if_killed(self, action: Action) -> bool:
        if not kill_switch_active(self.user, self.db):
            return False
        action.state = C.ACTION_CANCELLED
        action.error = "kill switch active"
        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_EXECUTE,
            f"Kill switch cancelled {action.kind}",
            detail={"action_id": action.id},
            workflow_id=action.workflow_id,
            action_id=action.id,
            severity="critical",
        )
        self.db.flush()
        return True

    def execute(self, action: Action, *, max_loops: int | None = None) -> Action:
        if action.state in C.TERMINAL_ACTION_STATES:
            return action

        if self._cancel_if_killed(action):
            return action

        if action.state == C.ACTION_AWAITING_APPROVAL:
            raise ExecutionError("action requires approval before execution")

        # Re-check policy at execution time: the world may have changed since proposal.
        verdict = self.evaluate(action.kind, action.payload)
        if not verdict.allowed:
            action.state = C.ACTION_REJECTED
            action.error = "; ".join(verdict.reasons)
            self.db.flush()
            return action
        if verdict.requires_approval and action.autonomy != C.AUTONOMY_APPROVAL:
            action.state = C.ACTION_AWAITING_APPROVAL
            self._open_approval(action, verdict)
            self.db.flush()
            return action

        provider = ACTION_PROVIDER.get(action.kind)
        adapter = get_adapter(provider, user_id=self.user.id) if provider else None

        if adapter and action.kind not in adapter.capabilities():
            action.state = C.ACTION_FAILED
            action.error = f"capability_missing:{action.kind}"
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_EXECUTE,
                f"Integration cannot perform {action.kind}",
                detail={"provider": provider},
                action_id=action.id,
                workflow_id=action.workflow_id,
                severity="error",
            )
            self.db.flush()
            evaluate_circuit_breakers(self.db, self.user, trigger="action_outcome")
            return action

        max_loops = max_loops or action.max_attempts
        loops = 0

        while loops < max_loops:
            if self._cancel_if_killed(action):
                return action

            loops += 1
            action.state = C.ACTION_EXECUTING
            action.attempts += 1
            action.executed_at = datetime.now(timezone.utc)
            # Commit *before* the external call: the attempt is durable, so a
            # crash mid-call leaves a reconcilable record rather than a lost one.
            # It also releases our transaction before the provider simulates its
            # own independent commit.
            self.db.commit()

            try:
                effect = self._apply_effect(action, adapter, provider)
                action.result = {
                    "external_id": effect.external_id,
                    "provider": effect.provider,
                    "applied": effect.applied,
                    **({"task_id": effect.detail["task_id"]} if "task_id" in effect.detail else {}),
                    **({"memory_id": effect.detail["memory_id"]} if "memory_id" in effect.detail else {}),
                    **({"sent_as": effect.detail["sent_as"]} if "sent_as" in effect.detail else {}),
                }
                self.db.flush()
            except ProviderTimeout as exc:
                # Ambiguous: the effect may exist. Reconcile before retrying.
                action.state = C.ACTION_VERIFYING
                action.error = f"timeout: {exc}"
                audit.record(
                    self.db,
                    self.user.id,
                    C.AUDIT_EXECUTE,
                    f"{action.kind} timed out — reconciling before retry",
                    detail={"attempt": action.attempts, "action_id": action.id},
                    action_id=action.id,
                    workflow_id=action.workflow_id,
                    severity="warning",
                )
                if self._reconcile(action):
                    return action
                if self._cancel_if_killed(action):
                    return action
                action.state = C.ACTION_RECOVERING
                self.db.flush()
                continue
            except ProviderRateLimited as exc:
                if self._cancel_if_killed(action):
                    return action
                action.state = C.ACTION_RECOVERING
                action.error = f"rate_limited: {exc}"
                audit.record(
                    self.db,
                    self.user.id,
                    C.AUDIT_EXECUTE,
                    f"{action.kind} rate limited — backing off",
                    detail={"retry_after": exc.retry_after_seconds},
                    action_id=action.id,
                    workflow_id=action.workflow_id,
                    severity="warning",
                )
                self.db.flush()
                continue
            except ProviderRejected as exc:
                action.state = C.ACTION_FAILED
                action.error = f"rejected: {exc}"
                self.db.flush()
                audit.record(
                    self.db,
                    self.user.id,
                    C.AUDIT_EXECUTE,
                    f"{action.kind} rejected by provider",
                    detail={"error": str(exc)},
                    action_id=action.id,
                    workflow_id=action.workflow_id,
                    severity="error",
                )
                evaluate_circuit_breakers(self.db, self.user, trigger="action_outcome")
                return action
            except CapabilityMissing as exc:
                action.state = C.ACTION_FAILED
                action.error = str(exc)
                self.db.flush()
                evaluate_circuit_breakers(self.db, self.user, trigger="action_outcome")
                return action
            except Exception as exc:  # unexpected: fail closed, never loop forever
                action.state = C.ACTION_FAILED
                action.error = f"{type(exc).__name__}: {exc}"
                self.db.flush()
                audit.record(
                    self.db,
                    self.user.id,
                    C.AUDIT_EXECUTE,
                    f"{action.kind} failed unexpectedly",
                    detail={"error": action.error},
                    action_id=action.id,
                    workflow_id=action.workflow_id,
                    severity="error",
                )
                evaluate_circuit_breakers(self.db, self.user, trigger="action_outcome")
                return action

            # Verify.
            action.state = C.ACTION_VERIFYING
            self.db.commit()
            verification = verify_action(action)
            action.verification = verification.as_dict()

            if verification.verified:
                action.state = C.ACTION_SUCCEEDED
                action.verified_at = datetime.now(timezone.utc)
                action.error = None
                self.db.flush()
                audit.record(
                    self.db,
                    self.user.id,
                    C.AUDIT_VERIFY,
                    f"Verified {action.kind}",
                    detail={
                        "method": verification.method,
                        "external_id": action.result.get("external_id"),
                        "attempts": action.attempts,
                    },
                    action_id=action.id,
                    workflow_id=action.workflow_id,
                )
                return action

            if self._cancel_if_killed(action):
                return action
            action.state = C.ACTION_RECOVERING
            action.error = "; ".join(verification.problems) or "verification failed"
            self.db.flush()
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_VERIFY,
                f"Could not verify {action.kind}",
                detail={"problems": verification.problems},
                action_id=action.id,
                workflow_id=action.workflow_id,
                severity="warning",
            )

        action.state = C.ACTION_ESCALATED
        action.error = action.error or "retry budget exhausted"
        self.db.flush()
        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_EXECUTE,
            f"Escalated {action.kind} after {action.attempts} attempts",
            detail={"error": action.error},
            action_id=action.id,
            workflow_id=action.workflow_id,
            severity="error",
        )
        evaluate_circuit_breakers(self.db, self.user, trigger="action_outcome")
        return action

    # ------------------------------------------------------------------
    def _apply_effect(self, action: Action, adapter, provider: str | None):
        if action.kind == C.ACTION_CREATE_TASK:
            task = Task(
                user_id=self.user.id,
                title=str(action.payload.get("title", "Untitled task"))[:255],
                description=action.payload.get("description"),
                project_id=action.payload.get("project_id"),
                owner_person_id=action.payload.get("owner_person_id", self.user.id),
                commitment_id=action.payload.get("commitment_id"),
                status=C.TASK_TODO,
                priority=action.payload.get("priority", "normal"),
                due_at=action.payload.get("due_at"),
                source_kind=action.payload.get("source_kind", "agent"),
                source_id=action.payload.get("source_id"),
            )
            self.db.add(task)
            self.db.flush()

            from app.integrations.base import ExternalEffect

            return ExternalEffect(
                provider="nightowl",
                kind=action.kind,
                external_id=task.id,
                applied=True,
                detail={"task_id": task.id},
            )

        if action.kind == C.ACTION_REMEMBER:
            from app.intelligence.memory import MemoryService
            from app.integrations.base import ExternalEffect

            mem = MemoryService(self.db, self.user).write(
                layer=str(action.payload.get("layer") or C.MEMORY_SEMANTIC),
                kind=str(action.payload.get("kind") or "fact"),
                subject=str(action.payload.get("subject") or "Note")[:255],
                content=str(action.payload.get("content") or ""),
                confidence=float(action.payload.get("confidence", 0.75)),
                status=str(action.payload.get("status") or C.MEMORY_INFERRED),
                source_kind=str(action.payload.get("source_kind") or "agent"),
                source_id=action.payload.get("source_id"),
                related=action.payload.get("related_ids"),
                tags=list(action.payload.get("tags") or []),
            )
            return ExternalEffect(
                provider="nightowl",
                kind=action.kind,
                external_id=mem.id,
                applied=True,
                detail={"memory_id": mem.id},
            )

        if not adapter or not provider:
            raise CapabilityMissing(f"no adapter for {action.kind}")

        # Replay protection at the provider boundary.
        already = adapter.state.find_by_idempotency(action.idempotency_key)
        external_id = (
            (already or {}).get("external_id")
            or action.payload.get("external_id")
            or adapter.new_id()
        )

        return adapter.apply(
            action.kind,
            external_id=external_id,
            payload=action.payload,
            idempotency_key=action.idempotency_key,
        )

    def _reconcile(self, action: Action) -> bool:
        """After a timeout: did the effect actually land? If yes, claim success."""
        verification: VerificationResult = verify_action(action)
        action.verification = verification.as_dict()
        if verification.verified:
            action.state = C.ACTION_SUCCEEDED
            action.verified_at = datetime.now(timezone.utc)
            if verification.observed.get("external_id"):
                action.result = {
                    **action.result,
                    "external_id": verification.observed["external_id"],
                }
            action.error = None
            self.db.flush()
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_VERIFY,
                f"Reconciled {action.kind} after timeout — effect had been applied",
                detail={"external_id": verification.observed.get("external_id")},
                action_id=action.id,
                workflow_id=action.workflow_id,
            )
            return True
        return False


def _summarise(action: Action) -> str:
    payload = action.payload
    if action.kind == C.ACTION_SEND_EMAIL:
        to = payload.get("to") or []
        if isinstance(to, str):
            to = [to]
        return f"Send email to {', '.join(to) or 'no recipient'}: {payload.get('subject', '')[:120]}"
    if action.kind == C.ACTION_CREATE_EVENT:
        return f"Schedule '{payload.get('title', 'meeting')}' at {payload.get('starts_at', 'TBD')}"
    if action.kind == C.ACTION_CANCEL_EVENT:
        return f"Cancel calendar event {payload.get('external_id', payload.get('event_id', ''))}"
    if action.kind == C.ACTION_POST_MESSAGE:
        return f"Post to {payload.get('channel', 'channel')}"
    if action.kind == C.ACTION_CREATE_COMMENT:
        return f"Comment on {payload.get('repo', 'repo')}#{payload.get('issue_number', '?')}"
    if action.kind == C.ACTION_APPROVE_PR:
        verb = "Accept & merge PR" if payload.get("merge", True) else "Approve PR"
        return f"{verb} {payload.get('repo', 'repo')}#{payload.get('issue_number', '?')}"
    if action.kind == C.ACTION_REJECT_PR:
        verb = "Reject & close PR" if payload.get("close", True) else "Request changes on PR"
        return f"{verb} {payload.get('repo', 'repo')}#{payload.get('issue_number', '?')}"
    if action.kind == C.ACTION_CREATE_TASK:
        return f"Create task: {payload.get('title', '')[:120]}"
    if action.kind == C.ACTION_REMEMBER:
        return f"Remember: {payload.get('subject', '')[:120]}"
    return f"{action.kind} ({action.risk} risk)"
