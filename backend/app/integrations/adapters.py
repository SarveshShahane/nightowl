"""Provider adapters.

Each adapter owns exactly one provider's payload shape and capability set. None
of them contain policy, scheduling or memory logic — that belongs to the engine.
"""

from __future__ import annotations

from typing import Any

from app.core import constants as C
from app.core.config.settings import settings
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

    def list_busy(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        """Return confirmed external calendar events overlapping [start_iso, end_iso]."""
        from sqlalchemy import select
        from app.db.models import ExternalRecord
        from app.db.session import SessionLocal

        busy: list[dict[str, Any]] = []
        with SessionLocal() as db:
            for record in db.scalars(
                select(ExternalRecord).where(
                    ExternalRecord.provider == self.provider,
                    ExternalRecord.kind == C.ACTION_CREATE_EVENT,
                )
            ):
                payload = record.payload or {}
                if payload.get("status") == "cancelled":
                    continue
                starts_at = payload.get("starts_at")
                ends_at = payload.get("ends_at")
                if not starts_at or not ends_at:
                    continue
                if str(ends_at) < start_iso or str(starts_at) > end_iso:
                    continue
                busy.append(
                    {
                        "external_id": record.external_id,
                        "title": payload.get("title", "Busy"),
                        "starts_at": starts_at,
                        "ends_at": ends_at,
                    }
                )
        return busy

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
        channel = payload.get("channel") or payload.get("channel_id") or payload.get("slack_user_id")
        if not channel:
            raise ProviderRejected("post_message requires a channel")
        text = payload.get("text")
        if text is None:
            text = payload.get("body", "")
        result: dict[str, Any] = {
            "channel": channel,
            "text": str(text),
            "thread_ts": payload.get("thread_ts"),
        }
        if payload.get("slack_user_id"):
            result["slack_user_id"] = str(payload["slack_user_id"])
        if payload.get("via_bot") is not None:
            result["via_bot"] = bool(payload["via_bot"])
        if payload.get("as_bot") is not None:
            result["as_bot"] = bool(payload["as_bot"])
        return result


class GitHubAdapter(BaseMockAdapter):
    provider = "github"
    prefix = "gh"

    def normalize(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        repo = str(payload.get("repo") or "").strip()
        if not repo:
            raise ProviderRejected("GitHub actions require a repo")
        if kind == C.ACTION_APPROVE_PR:
            issue_number = payload.get("issue_number") or payload.get("number") or payload.get("pr_number")
            if not issue_number:
                raise ProviderRejected("GitHub approve_pr requires issue_number")
            merge = bool(payload.get("merge", True))
            merge_method = str(payload.get("merge_method") or "merge").lower()
            if merge_method not in {"merge", "squash", "rebase"}:
                merge_method = "merge"
            body = str(
                payload.get("body")
                if payload.get("body") is not None
                else payload.get("comment") or payload.get("text") or ""
            ).strip()
            return {
                "repo": repo,
                "issue_number": int(issue_number),
                "body": body,
                "merge": merge,
                "merge_method": merge_method,
                "merged": merge,
                "state": "closed" if merge else "open",
                "review_state": "APPROVED",
                "review_states": ["APPROVED"],
            }
        if kind == C.ACTION_REJECT_PR:
            issue_number = payload.get("issue_number") or payload.get("number") or payload.get("pr_number")
            if not issue_number:
                raise ProviderRejected("GitHub reject_pr requires issue_number")
            close = bool(payload.get("close", True))
            body = str(
                payload.get("body")
                if payload.get("body") is not None
                else payload.get("comment") or payload.get("text") or ""
            ).strip()
            return {
                "repo": repo,
                "issue_number": int(issue_number),
                "body": body or "Requesting changes / closing pull request.",
                "close": close,
                "merged": False,
                "state": "closed" if close else "open",
                "review_state": "CHANGES_REQUESTED",
                "review_states": ["CHANGES_REQUESTED"],
            }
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


def get_adapter(provider: str, *, user_id: str | None = None) -> BaseMockAdapter:
    if settings.integration_mode == "live":
        if provider == "gmail":
            from app.integrations.google_live import LiveGmailAdapter

            return LiveGmailAdapter(user_id=user_id)
        if provider == "google_calendar":
            from app.integrations.google_live import LiveGoogleCalendarAdapter

            return LiveGoogleCalendarAdapter(user_id=user_id)
        if provider == "slack":
            from app.integrations.slack_live import LiveSlackAdapter

            return LiveSlackAdapter(user_id=user_id)
        if provider == "github":
            from app.integrations.github_live import LiveGitHubAdapter

            return LiveGitHubAdapter(user_id=user_id)

    factory = _ADAPTERS.get(provider)
    if not factory:
        raise CapabilityMissing(f"No adapter registered for provider {provider}")
    return factory()
