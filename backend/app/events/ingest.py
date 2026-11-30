"""Event ingestion.

The single write path into NightOwl. Responsibilities:
  * deterministic idempotency keys (replay-safe webhooks),
  * untrusted-content scanning before anything is interpreted,
  * an event inbox row that a worker can claim and a crashed worker can release.

Nothing here interprets content. Interpretation happens in the orchestrator, so
an ingestion bug can never cause an action.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.security import prompt_guard
from app.core.security.circuit_breaker import evaluate_circuit_breakers
from app.db.models import Event, User
from app.events.normalize import normalize
from app.observability import audit


def _idempotency_key(source: str, event_type: str, external_id: str) -> str:
    return f"{source}:{event_type}:{external_id}"


def _fallback_external_id(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return "sha256-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def ingest(
    db: Session,
    user: User,
    *,
    source: str,
    payload: dict[str, Any],
    event_type: str | None = None,
    idempotency_key: str | None = None,
    sensitivity: str = "normal",
) -> tuple[Event, bool]:
    """Return (event, created). Replays return the original row untouched."""
    normalized = normalize(source, payload)
    resolved_type = event_type or normalized.type
    key = idempotency_key or _idempotency_key(
        source,
        resolved_type,
        normalized.external_id or _fallback_external_id(payload),
    )

    existing = db.scalar(select(Event).where(Event.idempotency_key == key))
    if existing:
        return existing, False

    guard = prompt_guard.scan(
        f"{normalized.subject or ''}\n{normalized.text}".strip(),
        html=normalized.html,
        headers={
            "from": normalized.actor,
            "reply_to": normalized.reply_to,
            **normalized.headers,
        },
        attachments=normalized.attachments,
        internal_domains=(user.policies or {}).get("internal_domains", []),
    )

    payload_dict = normalized.to_payload()
    if guard.hidden_stripped or guard.cleaned_text:
        # Preserve subject intact; replace body text with sanitized visible text
        # so stripped hidden HTML or zero-width injections never reach reasoning.
        subj_prefix = f"{normalized.subject or ''}\n"
        cleaned_body = guard.cleaned_text
        if normalized.subject and cleaned_body.startswith(subj_prefix):
            cleaned_body = cleaned_body[len(subj_prefix) :]
        elif normalized.subject and cleaned_body.startswith(normalized.subject):
            cleaned_body = cleaned_body[len(normalized.subject) :].lstrip("\n")
        payload_dict["text"] = cleaned_body
    payload_dict["hidden_stripped"] = guard.hidden_stripped

    event = Event(
        user_id=user.id,
        source=source,
        type=resolved_type,
        external_id=normalized.external_id,
        actor=normalized.actor,
        occurred_at=normalized.occurred_at,
        payload=payload_dict,
        sensitivity=sensitivity,
        content_trust=guard.trust,
        guard_notes=guard.notes,
        idempotency_key=key,
        processing_status="quarantined" if guard.suspicious else "pending",
    )
    db.add(event)
    db.flush()

    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        f"Observed {resolved_type} from {source}",
        detail={
            "event_id": event.id,
            "actor": event.actor,
            "guard": guard.as_dict(),
            **(
                {"parse_warnings": normalized.parse_warnings}
                if normalized.parse_warnings
                else {}
            ),
        },
        severity="warning" if (guard.suspicious or guard.hidden_stripped or normalized.parse_warnings) else "info",
    )

    if guard.hidden_stripped and not guard.suspicious:
        audit.record(
            db,
            user.id,
            C.AUDIT_SECURITY,
            "Stripped hidden untrusted instructions from content",
            detail={
                "event_id": event.id,
                "rules": guard.matched_rules,
                "notes": guard.notes,
            },
            severity="warning",
        )

    if guard.suspicious:
        audit.record(
            db,
            user.id,
            C.AUDIT_SECURITY,
            "Blocked untrusted content that tried to issue instructions",
            detail={
                "event_id": event.id,
                "rules": guard.matched_rules,
                "notes": guard.notes,
                "score": guard.score,
            },
            severity="critical",
        )
        evaluate_circuit_breakers(db, user, trigger="quarantine")

    return event, True


def claim_next(db: Session, user_id: str, *, limit: int = 1) -> list[Event]:
    """Claim pending events. Stale `processing` rows are reclaimable."""
    now = datetime.now(timezone.utc)
    stale_before = now - timedelta(minutes=5)

    rows = list(
        db.scalars(
            select(Event)
            .where(
                Event.user_id == user_id,
                Event.processing_status.in_(["pending", "processing"]),
            )
            .order_by(Event.occurred_at)
            .limit(limit * 3)
        )
    )

    claimed: list[Event] = []
    for row in rows:
        if row.processing_status == "processing":
            claimed_at = row.claimed_at
            if claimed_at and claimed_at.tzinfo is None:
                claimed_at = claimed_at.replace(tzinfo=timezone.utc)
            if claimed_at and claimed_at > stale_before:
                continue
        row.processing_status = "processing"
        row.claimed_at = now
        row.attempts += 1
        claimed.append(row)
        if len(claimed) >= limit:
            break
    db.flush()
    return claimed


def mark_processed(db: Session, event: Event, *, note: str | None = None) -> None:
    event.processing_status = "processed"
    event.processed_at = datetime.now(timezone.utc)
    event.error = note
    db.flush()


def mark_ignored(db: Session, event: Event, *, reason: str) -> None:
    event.processing_status = "ignored"
    event.processed_at = datetime.now(timezone.utc)
    event.error = reason
    db.flush()


def mark_failed(db: Session, event: Event, *, error: str) -> None:
    event.processing_status = "failed"
    event.error = error[:1000]
    db.flush()
