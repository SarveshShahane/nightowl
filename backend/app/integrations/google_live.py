"""Live Google OAuth, Gmail, and Google Calendar integrations."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import Any, Callable
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.config.settings import settings
from app.core.security.crypto import decrypt_token
from app.db.models import Conversation, Event, ExternalRecord, Integration, Person, User
from app.db.session import SessionLocal
from app.integrations.base import (
    ExternalEffect,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTimeout,
)
from app.integrations.adapters import BaseMockAdapter, GmailAdapter, GoogleCalendarAdapter

log = logging.getLogger("nightowl.google")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3/calendars/primary"

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

# Short-lived in-memory access token cache: sha256(refresh_token) -> (access_token, expires_at)
_ACCESS_TOKEN_CACHE: dict[str, tuple[str, float]] = {}

# Hook for tests to inject httpx.MockTransport without monkeypatching globals everywhere.
_CLIENT_FACTORY: Callable[[], httpx.Client] = lambda: httpx.Client(timeout=15.0)


def set_http_client_factory(factory: Callable[[], httpx.Client] | None) -> None:
    global _CLIENT_FACTORY
    _CLIENT_FACTORY = factory or (lambda: httpx.Client(timeout=15.0))


def _clear_token_cache() -> None:
    _ACCESS_TOKEN_CACHE.clear()


# --------------------------------------------------------------------------
# OAuth state signing & URL helpers
# --------------------------------------------------------------------------
def create_oauth_state(user_id: str) -> str:
    """Create an HMAC-signed OAuth state token that survives server reloads."""
    exp = int(time.time()) + 900
    nonce = secrets.token_urlsafe(12)
    payload = f"{user_id}|{exp}|{nonce}"
    sig = hmac.new(
        settings.token_encryption_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:24]
    raw = f"{payload}|{sig}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def verify_oauth_state(state: str) -> str | None:
    """Validate an OAuth state token and return the embedded user_id or None."""
    if not state:
        return None
    try:
        padded = state + "=" * (-len(state) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        user_id, exp_str, nonce, sig = decoded.split("|", 3)
        if int(exp_str) < int(time.time()):
            return None
        payload = f"{user_id}|{exp_str}|{nonce}"
        expected = hmac.new(
            settings.token_encryption_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]
        if not hmac.compare_digest(sig, expected):
            return None
        return user_id
    except Exception:
        return None


def build_google_auth_url(state: str, *, redirect_uri: str | None = None) -> str:
    if not settings.google_client_id or not settings.google_client_secret:
        raise ProviderRejected(
            "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET must be set before connecting Google"
        )
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri or settings.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(GOOGLE_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code_for_tokens(code: str, *, redirect_uri: str | None = None) -> dict[str, Any]:
    if not settings.google_client_id or not settings.google_client_secret:
        raise ProviderRejected("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are not configured")
    with _CLIENT_FACTORY() as client:
        resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": redirect_uri or settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if resp.status_code >= 400:
        raise ProviderRejected(f"Google token exchange failed ({resp.status_code}): {resp.text[:200]}")
    return resp.json()


def fetch_google_userinfo(access_token: str) -> dict[str, Any]:
    with _CLIENT_FACTORY() as client:
        resp = client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if resp.status_code >= 400:
        raise ProviderRejected(f"Google userinfo request failed ({resp.status_code})")
    return resp.json()


def refresh_access_token(refresh_token: str, *, force: bool = False) -> str:
    key = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()
    now = time.monotonic()
    if not force and key in _ACCESS_TOKEN_CACHE:
        cached, exp = _ACCESS_TOKEN_CACHE[key]
        if exp > now + 60:
            return cached

    if not settings.google_client_id or not settings.google_client_secret:
        raise ProviderRejected("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are not configured")

    try:
        with _CLIENT_FACTORY() as client:
            resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "refresh_token": refresh_token,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "grant_type": "refresh_token",
                },
            )
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise ProviderTimeout(f"Google OAuth refresh timed out: {exc}") from exc

    if resp.status_code >= 500:
        raise ProviderTimeout(f"Google OAuth returned {resp.status_code}")
    if resp.status_code >= 400:
        _ACCESS_TOKEN_CACHE.pop(key, None)
        raise ProviderRejected(f"Google OAuth token rejected ({resp.status_code}); reconnect Google")

    data = resp.json()
    token = data.get("access_token")
    if not token:
        raise ProviderRejected("Google OAuth did not return an access_token")
    expires_in = int(data.get("expires_in") or 3500)
    _ACCESS_TOKEN_CACHE[key] = (token, now + expires_in)
    return token


# --------------------------------------------------------------------------
# Credential lookup & resilient HTTP transport
# --------------------------------------------------------------------------
def _load_google_credentials(provider: str, user_id: str | None) -> tuple[str, str]:
    """Return (refresh_token, account_email) from the stored Integration row."""
    with SessionLocal() as db:
        rows = list(
            db.scalars(
                select(Integration).where(
                    Integration.provider.in_([provider, "gmail", "google_calendar"]),
                    *(
                        [Integration.user_id == user_id]
                        if user_id
                        else []
                    ),
                )
            )
        )
        # Prefer the exact provider row if present with a token; otherwise sibling Google row.
        rows.sort(key=lambda r: (0 if r.provider == provider else 1))
        for row in rows:
            if row.status == C.INTEGRATION_DISCONNECTED or not row.encrypted_refresh_token:
                continue
            token = decrypt_token(row.encrypted_refresh_token)
            if token:
                return token, row.account_email or ""

    raise ProviderRejected(
        "Google account is not connected yet. Connect Google in Control -> Connected integrations."
    )


def _google_request(
    method: str,
    url: str,
    *,
    refresh_token: str,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | list[tuple[str, Any]] | None = None,
    allow_statuses: tuple[int, ...] = (),
) -> httpx.Response:
    token = refresh_access_token(refresh_token)
    for attempt in range(2):
        try:
            with _CLIENT_FACTORY() as client:
                resp = client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=json_body,
                    params=params,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderTimeout(f"Google API request timed out: {exc}") from exc

        if resp.status_code == 401 and attempt == 0:
            token = refresh_access_token(refresh_token, force=True)
            continue
        if resp.status_code in allow_statuses:
            return resp
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", "30") or 30)
            raise ProviderRateLimited("Google API rate limited", retry_after)
        if resp.status_code >= 500:
            raise ProviderTimeout(f"Google API returned {resp.status_code}")
        if resp.status_code >= 400:
            raise ProviderRejected(
                f"Google API rejected request ({resp.status_code}): {resp.text[:240]}"
            )
        return resp

    raise ProviderRejected("Google API authorization failed")


def _record_live_effect(
    provider: str,
    kind: str,
    external_id: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> None:
    """Persist an idempotency/mirror record locally so retries & busy reads stay consistent."""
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
        if provider == "google_calendar" and kind in (
            C.ACTION_UPDATE_EVENT,
            C.ACTION_CANCEL_EVENT,
        ):
            base = db.scalar(
                select(ExternalRecord).where(
                    ExternalRecord.provider == "google_calendar",
                    ExternalRecord.kind == C.ACTION_CREATE_EVENT,
                    ExternalRecord.external_id == external_id,
                )
            )
            if base:
                merged = dict(base.payload or {})
                if kind == C.ACTION_CANCEL_EVENT:
                    merged["status"] = "cancelled"
                else:
                    merged.update(payload)
                base.payload = merged
                base.version += 1
        db.commit()


def _message_id_for_key(idempotency_key: str) -> str:
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:24]
    return f"nightowl-{digest}@nightowl.agent"


# --------------------------------------------------------------------------
# Live Gmail & Calendar adapters
# --------------------------------------------------------------------------
class LiveGmailAdapter(GmailAdapter):
    """Real Gmail REST adapter implementing NightOwl's IntegrationAdapter contract."""

    def __init__(self, *, user_id: str | None = None) -> None:
        super().__init__()
        self.user_id = user_id

    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect:
        if kind not in self.capabilities():
            raise ProviderRejected(f"gmail cannot perform {kind}")
        normalized = self.normalize(kind, payload)

        cached = self.state.find_by_idempotency(idempotency_key)
        if cached:
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=cached["external_id"],
                applied=True,
                detail={"deduplicated": True, **cached["payload"]},
            )

        refresh_token, account_email = _load_google_credentials(self.provider, self.user_id)
        rfc_msg_id = _message_id_for_key(idempotency_key)

        # Check Gmail sent messages first in case a prior request succeeded before a timeout.
        probe = _google_request(
            "GET",
            f"{GMAIL_API_BASE}/messages",
            refresh_token=refresh_token,
            params={"q": f"rfc822msgid:{rfc_msg_id}", "maxResults": 1},
        )
        matches = (probe.json() or {}).get("messages") or []
        if matches:
            found_id = str(matches[0]["id"])
            _record_live_effect(self.provider, kind, found_id, idempotency_key, normalized)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=found_id,
                applied=True,
                detail={"deduplicated": True, **normalized},
            )

        msg = EmailMessage()
        if account_email:
            msg["From"] = account_email
        msg["To"] = ", ".join(normalized["to"])
        msg["Subject"] = normalized["subject"]
        msg["Message-ID"] = f"<{rfc_msg_id}>"
        if normalized.get("in_reply_to"):
            msg["In-Reply-To"] = str(normalized["in_reply_to"])
            msg["References"] = str(normalized["in_reply_to"])
        msg.set_content(normalized["body"])

        raw_encoded = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii").rstrip("=")
        body: dict[str, Any] = {"raw": raw_encoded}
        thread_id = normalized.get("thread_id")
        if isinstance(thread_id, str) and re.fullmatch(r"[0-9a-fA-F]{10,32}", thread_id):
            body["threadId"] = thread_id

        resp = _google_request(
            "POST",
            f"{GMAIL_API_BASE}/messages/send",
            refresh_token=refresh_token,
            json_body=body,
        )
        gmail_id = str((resp.json() or {}).get("id") or external_id)
        _record_live_effect(self.provider, kind, gmail_id, idempotency_key, normalized)
        return ExternalEffect(
            provider=self.provider,
            kind=kind,
            external_id=gmail_id,
            applied=True,
            detail=normalized,
        )

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        refresh_token, _ = _load_google_credentials(self.provider, self.user_id)
        resp = _google_request(
            "GET",
            f"{GMAIL_API_BASE}/messages/{external_id}",
            refresh_token=refresh_token,
            params=[("format", "metadata"), ("metadataHeaders", "Subject"), ("metadataHeaders", "To")],  # type: ignore[arg-type]
            allow_statuses=(404,),
        )
        if resp.status_code == 404:
            return None
        data = resp.json() or {}
        headers = {
            h["name"].lower(): h["value"]
            for h in (data.get("payload") or {}).get("headers", [])
            if "name" in h and "value" in h
        }
        to_list = [addr.lower() for _name, addr in getaddresses([headers.get("to", "")]) if addr]
        return {
            "external_id": external_id,
            "payload": {
                "subject": headers.get("subject", ""),
                "to": to_list,
            },
        }


class LiveGoogleCalendarAdapter(GoogleCalendarAdapter):
    """Real Google Calendar REST adapter supporting create, update, cancel, verify, and busy lookup."""

    def __init__(self, *, user_id: str | None = None) -> None:
        super().__init__()
        self.user_id = user_id

    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect:
        if kind not in self.capabilities():
            raise ProviderRejected(f"google_calendar cannot perform {kind}")
        normalized = self.normalize(kind, payload)

        cached = self.state.find_by_idempotency(idempotency_key)
        if cached:
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=cached["external_id"],
                applied=True,
                detail={"deduplicated": True, **cached["payload"]},
            )

        refresh_token, _ = _load_google_credentials(self.provider, self.user_id)

        if kind == C.ACTION_CANCEL_EVENT:
            _google_request(
                "DELETE",
                f"{CALENDAR_API_BASE}/events/{external_id}",
                refresh_token=refresh_token,
                allow_statuses=(204, 404, 410),
            )
            _record_live_effect(self.provider, kind, external_id, idempotency_key, normalized)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=external_id,
                applied=True,
                detail=normalized,
            )

        attendees = []
        for item in normalized.get("attendees") or []:
            if isinstance(item, dict) and item.get("email"):
                attendees.append({"email": item["email"], "displayName": item.get("name", "")})
            elif isinstance(item, str) and "@" in item:
                attendees.append({"email": item})

        event_body: dict[str, Any] = {
            "summary": normalized["title"],
            "description": normalized.get("description", ""),
            "start": {
                "dateTime": normalized["starts_at"],
                "timeZone": normalized.get("timezone") or "UTC",
            },
            "end": {
                "dateTime": normalized["ends_at"],
                "timeZone": normalized.get("timezone") or "UTC",
            },
            "extendedProperties": {"private": {"nightowl_idempotency": idempotency_key}},
        }
        if attendees:
            event_body["attendees"] = attendees

        if kind == C.ACTION_CREATE_EVENT:
            probe = _google_request(
                "GET",
                f"{CALENDAR_API_BASE}/events",
                refresh_token=refresh_token,
                params={"privateExtendedProperty": f"nightowl_idempotency={idempotency_key}"},
            )
            items = (probe.json() or {}).get("items") or []
            if items:
                created_id = str(items[0]["id"])
                _record_live_effect(self.provider, kind, created_id, idempotency_key, normalized)
                return ExternalEffect(
                    provider=self.provider,
                    kind=kind,
                    external_id=created_id,
                    applied=True,
                    detail={"deduplicated": True, **normalized},
                )

            resp = _google_request(
                "POST",
                f"{CALENDAR_API_BASE}/events",
                refresh_token=refresh_token,
                params={"sendUpdates": "all"} if attendees else None,
                json_body=event_body,
            )
            real_id = str((resp.json() or {}).get("id") or external_id)
            _record_live_effect(self.provider, kind, real_id, idempotency_key, normalized)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=real_id,
                applied=True,
                detail=normalized,
            )

        # ACTION_UPDATE_EVENT
        resp = _google_request(
            "PATCH",
            f"{CALENDAR_API_BASE}/events/{external_id}",
            refresh_token=refresh_token,
            params={"sendUpdates": "all"} if attendees else None,
            json_body=event_body,
        )
        updated_id = str((resp.json() or {}).get("id") or external_id)
        _record_live_effect(self.provider, kind, updated_id, idempotency_key, normalized)
        return ExternalEffect(
            provider=self.provider,
            kind=kind,
            external_id=updated_id,
            applied=True,
            detail=normalized,
        )

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        refresh_token, _ = _load_google_credentials(self.provider, self.user_id)
        resp = _google_request(
            "GET",
            f"{CALENDAR_API_BASE}/events/{external_id}",
            refresh_token=refresh_token,
            allow_statuses=(404, 410),
        )
        if resp.status_code in (404, 410):
            if kind == C.ACTION_CANCEL_EVENT:
                return {"external_id": external_id, "payload": {"status": "cancelled"}}
            return None
        item = resp.json() or {}
        start = _normalize_google_dt((item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date"))
        end = _normalize_google_dt((item.get("end") or {}).get("dateTime") or (item.get("end") or {}).get("date"))
        return {
            "external_id": str(item.get("id") or external_id),
            "payload": {
                "title": item.get("summary", ""),
                "starts_at": start,
                "ends_at": end,
                "status": "cancelled" if item.get("status") == "cancelled" else "confirmed",
            },
        }

    def list_busy(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        refresh_token, _ = _load_google_credentials(self.provider, self.user_id)
        resp = _google_request(
            "GET",
            f"{CALENDAR_API_BASE}/events",
            refresh_token=refresh_token,
            params={
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": start_iso,
                "timeMax": end_iso,
                "maxResults": 100,
            },
        )
        busy: list[dict[str, Any]] = []
        for item in (resp.json() or {}).get("items") or []:
            if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
                continue
            start = (item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date")
            end = (item.get("end") or {}).get("dateTime") or (item.get("end") or {}).get("date")
            if not start or not end:
                continue
            # All-day YYYY-MM-DD dates convert cleanly to UTC ISO boundaries.
            if len(start) == 10:
                start = f"{start}T00:00:00+00:00"
            if len(end) == 10:
                end = f"{end}T23:59:59+00:00"
            busy.append(
                {
                    "external_id": str(item.get("id") or ""),
                    "title": str(item.get("summary") or "Busy"),
                    "starts_at": start,
                    "ends_at": end,
                }
            )
        return busy


# --------------------------------------------------------------------------
# Inbound Gmail sync into Event inbox
# --------------------------------------------------------------------------
def _normalize_google_dt(raw: str | None) -> str | None:
    if not raw:
        return None
    if len(raw) == 10:
        return f"{raw}T00:00:00+00:00"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        return raw


def fetch_primary_calendar_timezone(refresh_token: str) -> str | None:
    """Return the user's Google Calendar IANA timeZone (e.g. 'Asia/Kolkata') if available."""
    from app.core.dates import safe_tz

    try:
        resp = _google_request(
            "GET",
            CALENDAR_API_BASE,
            refresh_token=refresh_token,
            allow_statuses=(404,),
        )
    except ProviderError:
        return None
    if resp.status_code != 200:
        return None
    tz_name = str((resp.json() or {}).get("timeZone") or "").strip()
    if not tz_name:
        return None
    # Validate IANA zone parses cleanly before persisting onto User.
    return str(safe_tz(tz_name).key) if hasattr(safe_tz(tz_name), "key") else tz_name


def _decode_b64url(data: str | None) -> bytes:
    if not data:
        return b""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _extract_mime_parts(payload: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    """Walk a Gmail message payload tree to extract plain text, HTML, and .ics attachments."""
    plain_chunks: list[str] = []
    html_chunks: list[str] = []
    attachments: list[dict[str, Any]] = []

    def walk(part: dict[str, Any]) -> None:
        mime = str(part.get("mimeType") or "").lower()
        filename = str(part.get("filename") or "")
        body = part.get("body") or {}
        raw_data = body.get("data")

        if mime == "text/calendar" or filename.lower().endswith(".ics"):
            if raw_data:
                attachments.append(
                    {
                        "filename": filename or "invite.ics",
                        "content_type": mime or "text/calendar",
                        "content": _decode_b64url(raw_data).decode("utf-8", errors="replace"),
                    }
                )
        elif mime == "text/plain" and raw_data and not filename:
            plain_chunks.append(_decode_b64url(raw_data).decode("utf-8", errors="replace"))
        elif mime == "text/html" and raw_data and not filename:
            html_chunks.append(_decode_b64url(raw_data).decode("utf-8", errors="replace"))

        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    return "\n".join(plain_chunks).strip(), "\n".join(html_chunks).strip(), attachments


_NOISE_CATEGORIES = {
    "CATEGORY_PROMOTIONS",
    "CATEGORY_SOCIAL",
    "CATEGORY_FORUMS",
    "CATEGORY_UPDATES",
}
_AUTOMATED_LOCAL_PARTS = {
    "noreply",
    "no-reply",
    "do-not-reply",
    "donotreply",
    "mailer-daemon",
    "postmaster",
    "bounce",
    "bounces",
    "notifications",
    "notification",
    "newsletter",
    "newsletters",
    "marketing",
    "updates",
    "alerts",
    "automated",
    "digest",
}
_METADATA_HEADERS = [
    ("format", "metadata"),
    ("metadataHeaders", "From"),
    ("metadataHeaders", "To"),
    ("metadataHeaders", "Reply-To"),
    ("metadataHeaders", "Subject"),
    ("metadataHeaders", "Date"),
    ("metadataHeaders", "List-Unsubscribe"),
    ("metadataHeaders", "List-Id"),
    ("metadataHeaders", "Auto-Submitted"),
    ("metadataHeaders", "Precedence"),
    ("metadataHeaders", "Feedback-ID"),
    ("metadataHeaders", "Content-Type"),
]


def _known_contacts_and_threads(db: Session, user: User) -> tuple[set[str], set[str]]:
    known_emails: set[str] = set()
    for person in db.scalars(select(Person).where(Person.user_id == user.id)):
        for email in person.emails or []:
            if email:
                known_emails.add(str(email).strip().lower())

    known_threads: set[str] = set()
    for conv in db.scalars(select(Conversation).where(Conversation.user_id == user.id)):
        for key in conv.thread_keys or []:
            if key:
                known_threads.add(str(key).strip())
    return known_emails, known_threads


def _should_skip_metadata(
    headers: dict[str, str],
    labels: set[str],
    sender_email: str,
    thread_id: str | None,
    *,
    known_emails: set[str],
    known_threads: set[str],
) -> str | None:
    """Return a skip reason for bulk/automated mail, or None if the message should be ingested."""
    if labels & {"DRAFT", "SPAM", "TRASH"}:
        return "ignored_label"

    sender = (sender_email or "").strip().lower()
    subject_low = headers.get("subject", "").lower()
    ctype_low = headers.get("content-type", "").lower()

    # Never drop known human contacts, active reply threads, or calendar invites.
    if sender and sender in known_emails:
        return None
    if thread_id and thread_id in known_threads:
        return None
    if (
        "text/calendar" in ctype_low
        or sender == "calendar-notification@google.com"
        or subject_low.startswith(
            ("invitation:", "updated invitation:", "canceled event:", "cancelled event:")
        )
    ):
        return None

    if labels & _NOISE_CATEGORIES:
        return "gmail_category_noise"
    if "list-unsubscribe" in headers or "list-id" in headers or "feedback-id" in headers:
        return "bulk_mailing_list"
    if headers.get("precedence", "").lower() in ("bulk", "list", "junk"):
        return "bulk_precedence"
    auto_submitted = headers.get("auto-submitted", "").strip().lower()
    if auto_submitted and auto_submitted != "no":
        return "auto_submitted"

    local_part = sender.split("@", 1)[0].split("+", 1)[0] if "@" in sender else ""
    if local_part in _AUTOMATED_LOCAL_PARTS or local_part.startswith(
        ("noreply", "no-reply", "donotreply", "do-not-reply")
    ):
        return "automated_sender"

    return None


def _list_candidate_messages(
    *,
    refresh_token: str,
    gmail_conn: Integration | None,
    max_results: int,
    query: str | None,
) -> tuple[list[dict[str, Any]], str | None, str]:
    """Fetch candidate message refs incrementally via Gmail historyId or via search query."""
    if settings.gmail_sync_incremental and gmail_conn and gmail_conn.sync_cursor and not query:
        hist_resp = _google_request(
            "GET",
            f"{GMAIL_API_BASE}/history",
            refresh_token=refresh_token,
            params={
                "startHistoryId": gmail_conn.sync_cursor,
                "historyTypes": "messageAdded",
                "labelId": "INBOX",
                "maxResults": max(20, max_results),
            },
            allow_statuses=(404,),
        )
        if hist_resp.status_code == 200:
            payload = hist_resp.json() or {}
            seen: set[str] = set()
            refs: list[dict[str, Any]] = []
            for entry in payload.get("history") or []:
                for added in entry.get("messagesAdded") or []:
                    msg = added.get("message") or {}
                    mid = str(msg.get("id") or "")
                    labels = set(msg.get("labelIds") or [])
                    if not mid or mid in seen:
                        continue
                    if labels & {"DRAFT", "SPAM", "TRASH"}:
                        continue
                    if labels and "INBOX" not in labels:
                        continue
                    seen.add(mid)
                    refs.append({"id": mid, "threadId": msg.get("threadId")})
                    if len(refs) >= max_results:
                        break
                if len(refs) >= max_results:
                    break
            return refs, str(payload.get("historyId") or gmail_conn.sync_cursor), "history"

    effective_query = (query or settings.gmail_sync_query or "in:inbox").strip()
    list_resp = _google_request(
        "GET",
        f"{GMAIL_API_BASE}/messages",
        refresh_token=refresh_token,
        params={"q": effective_query, "maxResults": max_results},
    )
    msg_refs = (list_resp.json() or {}).get("messages") or []

    next_cursor: str | None = gmail_conn.sync_cursor if gmail_conn else None
    if not next_cursor:
        prof = _google_request(
            "GET",
            f"{GMAIL_API_BASE}/profile",
            refresh_token=refresh_token,
            allow_statuses=(404,),
        )
        if prof.status_code == 200 and (prof.json() or {}).get("historyId"):
            next_cursor = str(prof.json()["historyId"])

    return msg_refs, next_cursor, "query"


def sync_google_inbox(
    db: Session,
    user: User,
    *,
    max_results: int = 10,
    process: bool = True,
    query: str | None = None,
) -> dict[str, Any]:
    """Pull filtered inbound Gmail messages into NightOwl's Event inbox."""
    from app.events.ingest import ingest
    from app.orchestrator import Orchestrator

    refresh_token, account_email = _load_google_credentials("gmail", user.id)
    cal_tz = fetch_primary_calendar_timezone(refresh_token)
    if cal_tz and cal_tz != "UTC" and user.timezone == settings.demo_timezone:
        user.timezone = cal_tz

    gmail_conn = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id,
            Integration.provider == "gmail",
        )
    )
    msg_refs, next_cursor, sync_mode = _list_candidate_messages(
        refresh_token=refresh_token,
        gmail_conn=gmail_conn,
        max_results=max_results,
        query=query,
    )

    known_ids = set(
        db.scalars(
            select(Event.external_id).where(
                Event.user_id == user.id,
                Event.source == "gmail",
            )
        )
    )
    known_emails, known_threads = _known_contacts_and_threads(db, user)

    ingested = 0
    skipped = 0
    skipped_reasons: dict[str, int] = {}
    latest_msg_history: str | None = None

    for ref in msg_refs:
        msg_id = str(ref.get("id") or "")
        if not msg_id or msg_id in known_ids:
            continue

        # Stage 1: Cheap metadata-only lookup to triage noise before downloading full bodies.
        meta_resp = _google_request(
            "GET",
            f"{GMAIL_API_BASE}/messages/{msg_id}",
            refresh_token=refresh_token,
            params=_METADATA_HEADERS,
        )
        meta_data = meta_resp.json() or {}
        if meta_data.get("historyId"):
            latest_msg_history = str(meta_data["historyId"])

        labels = set(meta_data.get("labelIds") or [])
        meta_payload = meta_data.get("payload") or {}
        headers = {
            h["name"].lower(): h["value"]
            for h in meta_payload.get("headers", [])
            if "name" in h and "value" in h
        }
        _, from_addr = parseaddr(headers.get("from", ""))
        thread_id = meta_data.get("threadId") or ref.get("threadId")

        skip_reason = _should_skip_metadata(
            headers,
            labels,
            from_addr,
            thread_id,
            known_emails=known_emails,
            known_threads=known_threads,
        )
        if skip_reason:
            skipped += 1
            skipped_reasons[skip_reason] = skipped_reasons.get(skip_reason, 0) + 1
            continue

        # Stage 2: Fetch full body + attachments only for messages that pass header triage.
        has_inline_body = bool(
            (meta_payload.get("body") or {}).get("data") or meta_payload.get("parts")
        )
        if has_inline_body:
            msg_data = meta_data
            mime_payload = meta_payload
        else:
            detail_resp = _google_request(
                "GET",
                f"{GMAIL_API_BASE}/messages/{msg_id}",
                refresh_token=refresh_token,
                params={"format": "full"},
            )
            msg_data = detail_resp.json() or {}
            mime_payload = msg_data.get("payload") or {}
            headers = {
                h["name"].lower(): h["value"]
                for h in mime_payload.get("headers", [])
                if "name" in h and "value" in h
            }

        direction = (
            "outbound"
            if account_email and from_addr.lower() == account_email.lower()
            else "inbound"
        )
        plain_body, html_body, attachments = _extract_mime_parts(mime_payload)
        if not plain_body and msg_data.get("snippet"):
            plain_body = str(msg_data["snippet"])

        _, created = ingest(
            db,
            user,
            source="gmail",
            payload={
                "id": msg_id,
                "from": headers.get("from", ""),
                "to": headers.get("to", account_email),
                "reply_to": headers.get("reply-to"),
                "subject": headers.get("subject", "(No subject)"),
                "body": plain_body,
                "html": html_body or None,
                "sent_at": headers.get("date"),
                "thread_id": thread_id,
                "headers": headers,
                "attachments": attachments,
                "direction": direction,
            },
        )
        if created:
            ingested += 1
            known_ids.add(msg_id)

    now = datetime.now(timezone.utc)
    resolved_cursor = next_cursor or latest_msg_history
    for integration in db.scalars(
        select(Integration).where(
            Integration.user_id == user.id,
            Integration.provider.in_(["gmail", "google_calendar"]),
        )
    ):
        integration.last_sync_at = now
        integration.health_note = None
        if integration.provider == "gmail" and resolved_cursor:
            integration.sync_cursor = resolved_cursor
        if integration.encrypted_refresh_token:
            integration.status = C.INTEGRATION_CONNECTED
    db.commit()

    processed = 0
    if process and ingested > 0:
        results = Orchestrator(db, user).process_pending(limit=max_results)
        processed = len(results)

    return {
        "fetched": len(msg_refs),
        "skipped": skipped,
        "skipped_reasons": skipped_reasons,
        "sync_mode": sync_mode,
        "new_events": ingested,
        "processed": processed,
        "account_email": account_email,
    }
