"""Mock provider transport.

A small, honest simulator of an external provider. It commits in its *own*
session so provider state is genuinely independent of NightOwl's transaction —
which is what makes "the request timed out but the event was created" a real,
testable scenario instead of a mock that lies.

Fault injection is deterministic and stored in the database (`ProviderFault`), so
tests and the demo can reproduce timeouts, rate limits and rejections.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.db.models import ExternalRecord, ProviderFault
from app.db.session import SessionLocal
from app.integrations.base import (
    ExternalEffect,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTimeout,
)


class MockProviderState:
    """External provider state, isolated from the application transaction."""

    def __init__(self, provider: str):
        self.provider = provider

    # -- fault handling ----------------------------------------------------
    def _consume_fault(self, operation: str, match_key: str | None) -> str | None:
        with SessionLocal() as db:
            stmt = (
                select(ProviderFault)
                .where(
                    ProviderFault.provider == self.provider,
                    ProviderFault.operation == operation,
                    ProviderFault.remaining > 0,
                )
                .order_by(ProviderFault.created_at)
            )
            for fault in db.scalars(stmt):
                if fault.match_key and match_key and fault.match_key not in match_key:
                    continue
                fault.remaining -= 1
                db.commit()
                return fault.mode
        return None

    # -- writes ------------------------------------------------------------
    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect:
        fault = self._consume_fault(kind, idempotency_key)

        if fault == "reject":
            raise ProviderRejected(f"{self.provider} rejected {kind}")
        if fault == "rate_limit":
            raise ProviderRateLimited(f"{self.provider} rate limited {kind}", 15)
        if fault == "timeout_before_commit":
            # The provider never applied anything. No record is written.
            raise ProviderTimeout(f"{self.provider} timed out before applying {kind}")

        with SessionLocal() as db:
            existing = db.scalar(
                select(ExternalRecord).where(
                    ExternalRecord.provider == self.provider,
                    ExternalRecord.kind == kind,
                    ExternalRecord.idempotency_key == idempotency_key,
                )
            )
            if existing:
                # The provider is idempotent: same key, same effect, no duplicate.
                return ExternalEffect(
                    provider=self.provider,
                    kind=kind,
                    external_id=existing.external_id,
                    applied=True,
                    detail={"deduplicated": True, **existing.payload},
                )

            record = db.scalar(
                select(ExternalRecord).where(
                    ExternalRecord.provider == self.provider,
                    ExternalRecord.kind == kind,
                    ExternalRecord.external_id == external_id,
                )
            )
            if record:
                record.payload = payload
                record.idempotency_key = idempotency_key
                record.version += 1
            else:
                db.add(
                    ExternalRecord(
                        provider=self.provider,
                        kind=kind,
                        external_id=external_id,
                        idempotency_key=idempotency_key,
                        payload=payload,
                    )
                )

            # Mirror calendar updates/cancellations onto the original event record
            # so availability reads stay consistent with provider mutations.
            if self.provider == "google_calendar" and kind in (
                "update_calendar_event",
                "cancel_calendar_event",
            ):
                base_event = db.scalar(
                    select(ExternalRecord).where(
                        ExternalRecord.provider == "google_calendar",
                        ExternalRecord.kind == "create_calendar_event",
                        ExternalRecord.external_id == external_id,
                    )
                )
                if base_event:
                    updated_payload = dict(base_event.payload or {})
                    if kind == "cancel_calendar_event":
                        updated_payload["status"] = "cancelled"
                    else:
                        updated_payload.update(payload)
                    base_event.payload = updated_payload
                    base_event.version += 1

            db.commit()

        if fault == "timeout_after_commit":
            # The dangerous case: the effect exists but NightOwl does not know.
            raise ProviderTimeout(f"{self.provider} timed out after applying {kind}")

        return ExternalEffect(
            provider=self.provider,
            kind=kind,
            external_id=external_id,
            applied=True,
            detail={"version": 1, **payload},
        )

    # -- reads -------------------------------------------------------------
    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        with SessionLocal() as db:
            record = db.scalar(
                select(ExternalRecord).where(
                    ExternalRecord.provider == self.provider,
                    ExternalRecord.kind == kind,
                    ExternalRecord.external_id == external_id,
                )
            )
            if not record:
                return None
            return {
                "external_id": record.external_id,
                "kind": record.kind,
                "version": record.version,
                "payload": record.payload,
                "idempotency_key": record.idempotency_key,
                "updated_at": record.updated_at.isoformat(),
            }

    def find_by_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        with SessionLocal() as db:
            record = db.scalar(
                select(ExternalRecord).where(
                    ExternalRecord.provider == self.provider,
                    ExternalRecord.idempotency_key == idempotency_key,
                )
            )
            if not record:
                return None
            return {
                "external_id": record.external_id,
                "kind": record.kind,
                "payload": record.payload,
            }

    def count_effects(self, kind: str, since: datetime | None = None) -> int:
        with SessionLocal() as db:
            stmt = select(ExternalRecord).where(
                ExternalRecord.provider == self.provider, ExternalRecord.kind == kind
            )
            return len(list(db.scalars(stmt)))

    # -- test/demo helpers -------------------------------------------------
    @staticmethod
    def inject_fault(
        provider: str,
        operation: str,
        mode: str,
        *,
        match_key: str | None = None,
        times: int = 1,
    ) -> None:
        with SessionLocal() as db:
            db.add(
                ProviderFault(
                    provider=provider,
                    operation=operation,
                    mode=mode,
                    match_key=match_key,
                    remaining=times,
                )
            )
            db.commit()

    @staticmethod
    def new_external_id(prefix: str) -> str:
        return f"{prefix}_{uuid4().hex[:12]}"

    @staticmethod
    def clear_all(provider: str | None = None) -> None:
        from sqlalchemy import delete

        with SessionLocal() as db:
            stmt = delete(ExternalRecord)
            if provider:
                stmt = stmt.where(ExternalRecord.provider == provider)
            db.execute(stmt)
            db.execute(delete(ProviderFault))
            db.commit()


def record_live_effect(
    provider: str,
    kind: str,
    external_id: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> None:
    """Persist an idempotent live provider record so ExecutionEngine verification stays consistent."""
    with SessionLocal() as db:
        existing = db.scalar(
            select(ExternalRecord).where(
                ExternalRecord.provider == provider,
                ExternalRecord.kind == kind,
                ExternalRecord.idempotency_key == idempotency_key,
            )
        )
        if existing:
            existing.external_id = external_id
            existing.payload = payload
            existing.version += 1
        else:
            db.add(
                ExternalRecord(
                    provider=provider,
                    kind=kind,
                    external_id=external_id,
                    idempotency_key=idempotency_key,
                    payload=payload,
                )
            )
        db.commit()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
