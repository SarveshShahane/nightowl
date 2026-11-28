"""Provider adapters.

Each adapter owns exactly one provider's payload shape and capability set. None
of them contain policy, scheduling or memory logic — that belongs to the engine.
"""

from __future__ import annotations

from typing import Any

from app.core import constants as C
from app.integrations.base import (
    CapabilityMissing,
    ExternalEffect,
    PROVIDER_CAPABILITIES,
    ProviderRejected,
)
from app.integrations.mock import MockProviderState


class BaseMockAdapter:
    provider = "unknown"
    prefix = "rec"

    def __init__(self) -> None:
        self.state = MockProviderState(self.provider)

    def capabilities(self) -> set[str]:
        return set(PROVIDER_CAPABILITIES.get(self.provider, set()))

    def new_id(self) -> str:
        return MockProviderState.new_external_id(self.prefix)

    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect:
        if kind not in self.capabilities():
            raise CapabilityMissing(f"{self.provider} cannot perform {kind}")
        normalized = self.normalize(kind, payload)
        return self.state.apply(
            kind,
            external_id=external_id,
            payload=normalized,
            idempotency_key=idempotency_key,
        )

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(payload)

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        return self.state.read(kind, external_id)


class GmailAdapter(BaseMockAdapter):
    provider = "gmail"
    prefix = "msg"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        to = payload.get("to") or []
        if isinstance(to, str):
            to = [to]
        if not to:
            raise ProviderRejected("send_email requires at least one recipient")
        body = str(payload.get("body", ""))
        return {
            "to": [str(item).lower() for item in to],
            "subject": str(payload.get("subject", ""))[:250],
            "body": body,
            "thread_id": payload.get("thread_id"),
            "in_reply_to": payload.get("in_reply_to"),
            "sent_at": payload.get("sent_at"),
            "labels": ["SENT"],
        }


class GoogleCalendarAdapter(BaseMockAdapter):
    provider = "google_calendar"
    prefix = "evt"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if kind == C.ACTION_CANCEL_EVENT:
            return {"status": "cancelled", "reason": payload.get("reason")}
        starts_at = payload.get("starts_at")
        ends_at = payload.get("ends_at")
        if not starts_at or not ends_at:
            raise ProviderRejected("calendar event requires starts_at and ends_at")
        return {
            "title": str(payload.get("title", "Untitled"))[:250],
            "starts_at": starts_at,
            "ends_at": ends_at,
            "timezone": payload.get("timezone", "UTC"),
            "attendees": payload.get("attendees", []),
            "description": payload.get("description", ""),
            "location": payload.get("location"),
            "status": "confirmed",
            "conference": payload.get("conference"),
            "project_id": payload.get("project_id"),
        }


class SlackAdapter(BaseMockAdapter):
    provider = "slack"
    prefix = "slack"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        channel = payload.get("channel")
        if not channel:
            raise ProviderRejected("post_message requires a channel")
        return {
            "channel": channel,
            "text": str(payload.get("text", "")),
            "thread_ts": payload.get("thread_ts"),
        }


class GitHubAdapter(BaseMockAdapter):
    provider = "github"
    prefix = "gh"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not payload.get("repo"):
            raise ProviderRejected("GitHub actions require a repo")
        return dict(payload)


class InternalAdapter(BaseMockAdapter):
    """NightOwl's own store (tasks, memories). No external effect, still verified."""

    provider = "nightowl"
    prefix = "local"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(payload)


_ADAPTERS = {
    "gmail": GmailAdapter,
    "google_calendar": GoogleCalendarAdapter,
    "slack": SlackAdapter,
    "github": GitHubAdapter,
    "nightowl": InternalAdapter,
}


def get_adapter(provider: str) -> BaseMockAdapter:
    factory = _ADAPTERS.get(provider)
    if not factory:
        raise CapabilityMissing(f"No adapter registered for provider {provider}")
    return factory()
