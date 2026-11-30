"""Event normalization.

Every provider payload becomes one shape. Downstream code (intelligence, context,
workflows) never branches on `source` except for genuinely provider-specific
detail lookups.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

from app.core.security.validators import validate_ics, validate_structured_text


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
    from_name: str | None = None
    reply_to: str | None = None
    html: str | None = None
    headers: dict[str, Any] = field(default_factory=dict)
    ics_events: list[dict[str, Any]] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "subject": self.subject,
            "recipients": self.recipients,
            "attachments": self.attachments,
            "thread_key": self.thread_key,
            "from_name": self.from_name,
            "reply_to": self.reply_to,
            "ics_events": self.ics_events,
            "parse_warnings": self.parse_warnings,
            "raw": self.raw,
        }


def _parse_dt(value: Any, warnings: list[str] | None = None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        try:
            parsed = parsedate_to_datetime(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError, IndexError):
            if warnings is not None:
                warnings.append(f"unparseable_timestamp:{text[:80]}")
    return datetime.now(timezone.utc)


def _coerce_recipients(raw_to: Any) -> list[str]:
    if not raw_to:
        return []
    if isinstance(raw_to, str):
        items = [part.strip() for part in raw_to.split(",") if part.strip()]
    elif isinstance(raw_to, (list, tuple, set)):
        items = [str(item).strip() for item in raw_to if str(item).strip()]
    else:
        items = [str(raw_to).strip()]
    resolved: list[str] = []
    for item in items:
        _name, addr = parseaddr(item)
        resolved.append((addr or item).lower())
    return resolved


def _parse_sender(raw_sender: Any, explicit_name: Any = None) -> tuple[str | None, str | None]:
    if not raw_sender:
        return None, str(explicit_name) if explicit_name else None
    text = str(raw_sender).strip()
    parsed_name, parsed_email = parseaddr(text)
    actor = parsed_email or text
    name = str(explicit_name).strip() if explicit_name else (parsed_name or None)
    return actor, name


def normalize_email(payload: dict[str, Any]) -> NormalizedEvent:
    warnings: list[str] = list(payload.get("parse_warnings") or [])
    raw_sender = payload.get("from") or payload.get("sender")
    actor, from_name = _parse_sender(raw_sender, payload.get("from_name"))
    reply_to_actor, _ = _parse_sender(payload.get("reply_to"))
    body_text = str(payload.get("body") or payload.get("snippet") or "")
    attachments = list(payload.get("attachments") or [])
    ics_events: list[dict[str, Any]] = []

    for att in attachments:
        if not isinstance(att, dict):
            continue
        fname = str(att.get("filename") or "")
        ctype = str(att.get("content_type") or "").lower()
        content = att.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if ctype == "text/calendar" or fname.lower().endswith(".ics"):
            parsed_ics, ics_issues = validate_ics(content, body_text)
            if parsed_ics:
                ics_events.append(parsed_ics)
            warnings.extend(ics_issues)
        elif fname.lower().endswith((".csv", ".json", ".txt")):
            warnings.extend(validate_structured_text(fname, content))

    doc_name = payload.get("document_name")
    if isinstance(doc_name, str) and doc_name:
        warnings.extend(validate_structured_text(doc_name, body_text))

    return NormalizedEvent(
        source="gmail",
        type="email.received" if payload.get("direction", "inbound") == "inbound" else "email.sent",
        external_id=str(payload.get("id") or payload.get("external_id") or ""),
        actor=actor,
        occurred_at=_parse_dt(payload.get("sent_at") or payload.get("date"), warnings),
        subject=payload.get("subject"),
        text=body_text,
        recipients=_coerce_recipients(payload.get("to")),
        attachments=attachments,
        thread_key=payload.get("thread_id") or payload.get("thread_key"),
        from_name=from_name,
        reply_to=reply_to_actor,
        html=payload.get("html"),
        headers=dict(payload.get("headers") or {}),
        ics_events=ics_events,
        parse_warnings=warnings,
        raw=payload,
    )


def normalize_message(payload: dict[str, Any], *, source: str = "slack") -> NormalizedEvent:
    warnings: list[str] = []
    return NormalizedEvent(
        source=source,
        type=f"{source}.message",
        external_id=str(payload.get("id") or payload.get("external_id") or ""),
        actor=payload.get("user") or payload.get("author"),
        from_name=payload.get("from_name"),
        occurred_at=_parse_dt(payload.get("ts") or payload.get("created_at"), warnings),
        subject=payload.get("channel"),
        text=str(payload.get("text") or ""),
        recipients=_coerce_recipients(payload.get("mentions")),
        thread_key=payload.get("thread_ts") or payload.get("thread_id"),
        parse_warnings=warnings,
        raw=payload,
    )


def normalize_github(payload: dict[str, Any]) -> NormalizedEvent:
    warnings: list[str] = []
    repo = payload.get("repo")
    number = payload.get("number") or payload.get("issue_number")
    thread_key = (
        payload.get("thread_key")
        or (f"github:{repo}#{number}" if repo and number else repo)
    )
    return NormalizedEvent(
        source="github",
        type=str(payload.get("event_type") or "github.pull_request"),
        external_id=str(payload.get("id") or payload.get("number") or ""),
        actor=payload.get("author"),
        from_name=payload.get("from_name"),
        occurred_at=_parse_dt(payload.get("created_at"), warnings),
        subject=payload.get("title"),
        text=str(payload.get("body") or ""),
        thread_key=thread_key,
        parse_warnings=warnings,
        raw=payload,
    )


def normalize_calendar(payload: dict[str, Any]) -> NormalizedEvent:
    warnings: list[str] = []
    return NormalizedEvent(
        source="google_calendar",
        type="calendar.event_changed",
        external_id=str(payload.get("id") or ""),
        actor=payload.get("organizer"),
        occurred_at=_parse_dt(payload.get("updated_at"), warnings),
        subject=payload.get("summary"),
        text=str(payload.get("description") or ""),
        thread_key=payload.get("calendar_id"),
        parse_warnings=warnings,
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
