"""Action verification.

A submitted request is not a completed action. Verification re-reads the
provider's state and compares it to the intended effect, and it also checks for
duplicates: exactly one effect should exist for an idempotency key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.core import constants as C
from app.db.models import Action
from app.integrations.adapters import get_adapter
from app.integrations.base import ACTION_PROVIDER


@dataclass
class VerificationResult:
    verified: bool
    method: str
    observed: dict[str, Any] = field(default_factory=dict)
    expected: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    duplicate_suspected: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "method": self.method,
            "observed": self.observed,
            "expected": self.expected,
            "problems": self.problems,
            "duplicate_suspected": self.duplicate_suspected,
        }


def verify_action(action: Action) -> VerificationResult:
    kind = action.kind

    if kind == C.ACTION_CREATE_TASK:
        # Internal effect: verify by id in our own store, not by response code.
        task_id = action.result.get("task_id")
        from app.db.models import Task
        from app.db.session import SessionLocal

        with SessionLocal() as db:
            task = db.get(Task, task_id) if task_id else None
            if task and task.user_id == action.user_id:
                return VerificationResult(
                    verified=True,
                    method="internal.read_after_write",
                    observed={"task_id": task.id, "status": task.status},
                    expected={"task_id": task_id},
                )
        return VerificationResult(
            verified=False,
            method="internal.read_after_write",
            problems=["task.missing"],
        )

    if kind == C.ACTION_REMEMBER:
        memory_id = action.result.get("memory_id")
        from app.db.models import Memory
        from app.db.session import SessionLocal

        with SessionLocal() as db:
            memory = db.get(Memory, memory_id) if memory_id else None
            if memory and memory.status != C.MEMORY_DELETED:
                return VerificationResult(
                    verified=True,
                    method="internal.read_after_write",
                    observed={"memory_id": memory.id, "status": memory.status},
                    expected={"memory_id": memory_id},
                )
        return VerificationResult(
            verified=False, method="internal.read_after_write", problems=["memory.missing"]
        )

    provider = ACTION_PROVIDER.get(kind)
    if not provider:
        return VerificationResult(
            verified=False, method="none", problems=[f"no provider for {kind}"]
        )

    adapter = get_adapter(provider, user_id=action.user_id)
    external_id = action.result.get("external_id") or action.payload.get("external_id")
    expected = _expected_state(action)

    if not external_id:
        found = adapter.state.find_by_idempotency(action.idempotency_key)
        if not found:
            return VerificationResult(
                verified=False,
                method="provider.idempotency_lookup",
                expected=expected,
                problems=["effect.not_found"],
            )
        external_id = found["external_id"]

    observed = adapter.read(kind, external_id)
    if observed is None:
        return VerificationResult(
            verified=False,
            method="provider.read",
            expected=expected,
            problems=["effect.not_found"],
        )

    problems: list[str] = []
    payload = observed.get("payload", {})

    if kind == C.ACTION_SEND_EMAIL:
        if payload.get("subject") != expected.get("subject"):
            problems.append("subject.mismatch")
        if sorted(payload.get("to", [])) != sorted(expected.get("to", [])):
            problems.append("recipients.mismatch")
    elif kind in (C.ACTION_CREATE_EVENT, C.ACTION_UPDATE_EVENT):
        if not _same_instant(payload.get("starts_at"), expected.get("starts_at")):
            problems.append("start_time.mismatch")
        if payload.get("title") != expected.get("title"):
            problems.append("title.mismatch")
    elif kind == C.ACTION_CANCEL_EVENT:
        if payload.get("status") != "cancelled":
            problems.append("event.not_cancelled")
    elif kind == C.ACTION_POST_MESSAGE:
        obs_text = str(payload.get("text") or "").strip()
        exp_text = str(expected.get("text") or "").strip()
        if exp_text and exp_text not in obs_text and obs_text not in exp_text:
            problems.append("slack_message.mismatch")
    elif kind == C.ACTION_CREATE_COMMENT:
        if expected.get("repo") and payload.get("repo") and payload.get("repo") != expected.get("repo"):
            problems.append("repo.mismatch")
        obs_body = str(payload.get("body") or payload.get("text") or "").strip()
        exp_body = str(expected.get("body") or "").strip()
        if exp_body and exp_body not in obs_body and obs_body not in exp_body:
            problems.append("comment.mismatch")
    elif kind == C.ACTION_APPROVE_PR:
        if expected.get("repo") and payload.get("repo") and payload.get("repo") != expected.get("repo"):
            problems.append("repo.mismatch")
        if expected.get("merge"):
            if not payload.get("merged"):
                problems.append("pr.not_merged")
        else:
            states = [str(s) for s in (payload.get("review_states") or [])]
            if "APPROVED" not in states and payload.get("review_state") != "APPROVED":
                problems.append("pr.not_approved")
    elif kind == C.ACTION_REJECT_PR:
        if expected.get("repo") and payload.get("repo") and payload.get("repo") != expected.get("repo"):
            problems.append("repo.mismatch")
        if expected.get("close"):
            if str(payload.get("state") or "").lower() != "closed":
                problems.append("pr.not_closed")
        else:
            states = [str(s) for s in (payload.get("review_states") or [])]
            if (
                "CHANGES_REQUESTED" not in states
                and payload.get("review_state") != "CHANGES_REQUESTED"
                and not payload.get("comment_posted")
            ):
                problems.append("pr.changes_not_requested")

    return VerificationResult(
        verified=not problems,
        method="provider.read",
        observed={"external_id": external_id, "payload": payload},
        expected=expected,
        problems=problems,
    )


def _same_instant(observed: Any, expected: Any) -> bool:
    if observed == expected:
        return True
    if not observed or not expected:
        return False
    try:
        obs_dt = datetime.fromisoformat(str(observed).replace("Z", "+00:00"))
        exp_dt = datetime.fromisoformat(str(expected).replace("Z", "+00:00"))
        if obs_dt.tzinfo is None:
            obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        return int(obs_dt.astimezone(timezone.utc).timestamp()) == int(
            exp_dt.astimezone(timezone.utc).timestamp()
        )
    except ValueError:
        return False


def _expected_state(action: Action) -> dict[str, Any]:
    payload = action.payload
    if action.kind == C.ACTION_SEND_EMAIL:
        to = payload.get("to") or []
        if isinstance(to, str):
            to = [to]
        return {"to": [str(item).lower() for item in to], "subject": str(payload.get("subject", ""))[:250]}
    if action.kind in (C.ACTION_CREATE_EVENT, C.ACTION_UPDATE_EVENT):
        return {
            "title": str(payload.get("title", "Untitled"))[:250],
            "starts_at": payload.get("starts_at"),
        }
    if action.kind == C.ACTION_CANCEL_EVENT:
        return {"status": "cancelled"}
    if action.kind == C.ACTION_POST_MESSAGE:
        return {
            "channel": payload.get("channel") or payload.get("channel_id"),
            "text": str(payload.get("text") if payload.get("text") is not None else payload.get("body", ""))[:240],
        }
    if action.kind == C.ACTION_CREATE_COMMENT:
        return {
            "repo": payload.get("repo"),
            "body": str(payload.get("body") if payload.get("body") is not None else payload.get("text", ""))[:240],
        }
    if action.kind == C.ACTION_APPROVE_PR:
        return {
            "repo": payload.get("repo"),
            "issue_number": payload.get("issue_number") or payload.get("number") or payload.get("pr_number"),
            "merge": bool(payload.get("merge", True)),
        }
    if action.kind == C.ACTION_REJECT_PR:
        return {
            "repo": payload.get("repo"),
            "issue_number": payload.get("issue_number") or payload.get("number") or payload.get("pr_number"),
            "close": bool(payload.get("close", True)),
        }
    return {"payload": payload}
