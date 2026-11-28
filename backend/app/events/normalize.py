"""Event normalization.

Every provider payload becomes one shape. Downstream code (intelligence, context,
workflows) never branches on `source` except for genuinely provider-specific
detail lookups.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class NormalizedEvent:
    source: str
    type: str
    external_id: str
    actor: str | None
    occurred_at: datetime
    text: str
    subject: str | None = None
    recipients: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    thread_key: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "subject": self.subject,
            "recipients": self.recipients,
            "attachments": self.attachments,
            "thread_key": self.thread_key,
            "raw": self.raw,
        }


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def normalize_email(payload: dict[str, Any]) -> NormalizedEvent:
    sender = payload.get("from") or payload.get("sender")
    return NormalizedEvent(
        source="gmail",
        type="email.received" if payload.get("direction", "inbound") == "inbound" else "email.sent",
        external_id=str(payload.get("id") or payload.get("external_id") or ""),
        actor=sender,
        occurred_at=_parse_dt(payload.get("sent_at") or payload.get("date")),
        subject=payload.get("subject"),
        text=str(payload.get("body") or payload.get("snippet") or ""),
        recipients=[str(r) for r in (payload.get("to") or [])],
        attachments=list(payload.get("attachments") or []),
        thread_key=payload.get("thread_id") or payload.get("thread_key"),
        raw=payload,
    )


def normalize_message(payload: dict[str, Any], *, source: str = "slack") -> NormalizedEvent:
    return NormalizedEvent(
        source=source,
        type=f"{source}.message",
        external_id=str(payload.get("id") or payload.get("external_id") or ""),
        actor=payload.get("user") or payload.get("author"),
        occurred_at=_parse_dt(payload.get("ts") or payload.get("created_at")),
        subject=payload.get("channel"),
        text=str(payload.get("text") or ""),
        recipients=list(payload.get("mentions") or []),
        thread_key=payload.get("thread_ts") or payload.get("thread_id"),
        raw=payload,
    )


def normalize_github(payload: dict[str, Any]) -> NormalizedEvent:
    return NormalizedEvent(
        source="github",
        type="github.pull_request",
        external_id=str(payload.get("id") or payload.get("number") or ""),
        actor=payload.get("author"),
        occurred_at=_parse_dt(payload.get("created_at")),
        subject=payload.get("title"),
        text=str(payload.get("body") or ""),
        thread_key=payload.get("repo"),
        raw=payload,
    )


def normalize_calendar(payload: dict[str, Any]) -> NormalizedEvent:
    return NormalizedEvent(
        source="google_calendar",
        type="calendar.event_changed",
        external_id=str(payload.get("id") or ""),
        actor=payload.get("organizer"),
        occurred_at=_parse_dt(payload.get("updated_at")),
        subject=payload.get("summary"),
        text=str(payload.get("description") or ""),
        thread_key=payload.get("calendar_id"),
        raw=payload,
    )


NORMALIZERS = {
    "gmail": normalize_email,
    "slack": lambda p: normalize_message(p, source="slack"),
    "discord": lambda p: normalize_message(p, source="discord"),
    "github": normalize_github,
    "google_calendar": normalize_calendar,
}


def normalize(source: str, payload: dict[str, Any]) -> NormalizedEvent:
    normalizer = NORMALIZERS.get(source, normalize_email)
    return normalizer(payload)
