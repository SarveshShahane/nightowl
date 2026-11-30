"""Live Slack Web API, OAuth, Channel Sync, and Socket Mode integration."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.core.config.settings import settings
from app.core.control import kill_switch_active
from app.core.security.crypto import decrypt_token
from app.db.models import Event, Integration, User
from app.db.session import SessionLocal
from app.integrations.adapters import SlackAdapter
from app.integrations.base import (
    ExternalEffect,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTimeout,
)
from app.integrations.mock import record_live_effect

log = logging.getLogger("nightowl.slack")

SLACK_API_BASE = "https://slack.com/api"
SLACK_AUTH_URL = "https://slack.com/oauth/v2/authorize"
SLACK_BOT_SCOPES = [
    "channels:history",
    "channels:read",
    "groups:history",
    "groups:read",
    "im:history",
    "im:read",
    "im:write",
    "mpim:history",
    "mpim:read",
    "chat:write",
    "users:read",
    "users:read.email",
]

_CLIENT_FACTORY: Callable[[], httpx.Client] = lambda: httpx.Client(timeout=15.0)
_USER_MENTION_RE = re.compile(r"<@([UW][A-Z0-9]+)(?:\|([^>]+))?>")
_CHANNEL_MENTION_RE = re.compile(r"<#([CG][A-Z0-9]+)(?:\|([^>]+))?>")
_LINK_RE = re.compile(r"<((?:https?|mailto):[^|>]+)\|([^>]+)>")
_IGNORED_SUBTYPES = {
    "bot_message",
    "channel_join",
    "channel_leave",
    "channel_topic",
    "channel_purpose",
    "channel_name",
    "channel_archive",
    "message_deleted",
}


def set_http_client_factory(factory: Callable[[], httpx.Client] | None) -> None:
    """Override httpx client creation (used cleanly by tests with MockTransport)."""
    global _CLIENT_FACTORY
    _CLIENT_FACTORY = factory or (lambda: httpx.Client(timeout=15.0))


def _load_slack_tokens(user_id: str | None = None) -> tuple[str, str]:
    """Return (bot_token, app_token), checking encrypted DB Integration before .env fallback."""
    settings.reload_integration_env()
    bot_token = ""
    with SessionLocal() as db:
        stmt = select(Integration).where(Integration.provider == "slack")
        if user_id:
            stmt = stmt.where(Integration.user_id == user_id)
        conn = db.scalar(stmt)
        if conn and conn.encrypted_refresh_token:
            bot_token = decrypt_token(conn.encrypted_refresh_token) or ""
    if not bot_token:
        bot_token = settings.slack_bot_token.strip()
    if not bot_token:
        bot_token = settings.slack_user_token.strip()
    if not bot_token:
        raise ProviderRejected(
            "SLACK_BOT_TOKEN or SLACK_USER_TOKEN is not configured. Add it to backend/app/.env or connect Slack OAuth."
        )
    if bot_token.startswith("xapp-"):
        raise ProviderRejected(
            "SLACK_BOT_TOKEN starts with 'xapp-' (App-Level Token). Copy the Bot User OAuth Token ('xoxb-...') from Slack 'OAuth & Permissions' into SLACK_BOT_TOKEN, and keep 'xapp-...' in SLACK_APP_TOKEN."
        )
    return bot_token, settings.slack_app_token.strip()


def _candidate_slack_tokens(user_id: str | None = None) -> list[str]:
    """Return distinct configured Slack tokens (bot token first, optional user token second)."""
    bot_token, _ = _load_slack_tokens(user_id)
    tokens = [bot_token]
    user_token = settings.slack_user_token.strip()
    if user_token.startswith("xapp-"):
        raise ProviderRejected(
            "SLACK_USER_TOKEN starts with 'xapp-' (App-Level Token). Use a User OAuth Token ('xoxp-...') from Slack 'OAuth & Permissions'."
        )
    if user_token and user_token not in tokens:
        tokens.append(user_token)
    return tokens


def has_slack_credentials(db: Session, user_id: str) -> bool:
    settings.reload_integration_env()
    conn = db.scalar(
        select(Integration).where(
            Integration.user_id == user_id,
            Integration.provider == "slack",
        )
    )
    return bool(
        (conn and conn.encrypted_refresh_token)
        or settings.slack_bot_token.strip()
        or settings.slack_user_token.strip()
    )


def _slack_api(
    method_name: str,
    *,
    token: str,
    http_method: str = "GET",
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{SLACK_API_BASE}/{method_name}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with _CLIENT_FACTORY() as client:
            if http_method.upper() == "POST":
                resp = client.post(url, headers=headers, json=json_body or {}, params=params)
            else:
                resp = client.get(url, headers=headers, params=params)
    except httpx.TimeoutException as exc:
        raise ProviderTimeout(f"Slack {method_name} timed out: {exc}") from exc
    except httpx.HTTPError as exc:
        raise ProviderTimeout(f"Slack {method_name} transport error: {exc}") from exc

    if resp.status_code == 429:
        retry_after = int(resp.headers.get("Retry-After", "30") or 30)
        raise ProviderRateLimited(f"Slack rate limited on {method_name}", retry_after)
    if resp.status_code >= 400:
        raise ProviderRejected(f"Slack {method_name} HTTP {resp.status_code}: {resp.text[:200]}")

    data = resp.json() or {}
    if not data.get("ok"):
        err = str(data.get("error") or "unknown_error")
        if err == "ratelimited":
            retry_after = int(resp.headers.get("Retry-After", "30") or 30)
            raise ProviderRateLimited(f"Slack rate limited on {method_name}", retry_after)
        if err == "not_allowed_token_type":
            raise ProviderRejected(
                f"Slack {method_name} rejected token type (not_allowed_token_type): ensure SLACK_BOT_TOKEN starts with 'xoxb-' (Bot User OAuth Token) or SLACK_USER_TOKEN starts with 'xoxp-' (not 'xapp-')."
            )
        raise ProviderRejected(f"Slack {method_name} error: {err}")
    scopes_hdr = str(resp.headers.get("X-OAuth-Scopes") or "").strip()
    if scopes_hdr:
        data["_oauth_scopes"] = [s.strip() for s in scopes_hdr.split(",") if s.strip()]
    return data


def verify_slack_connection(
    *,
    bot_token: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Validate Slack bot token via auth.test and return workspace metadata."""
    token = bot_token or _load_slack_tokens(user_id)[0]
    if token.startswith("xapp-"):
        raise ProviderRejected(
            "SLACK_BOT_TOKEN starts with 'xapp-' (App-Level Token). Use the 'xoxb-...' Bot User OAuth Token instead."
        )
    info = _slack_api("auth.test", token=token, http_method="POST")
    return {
        "ok": True,
        "team": info.get("team"),
        "team_id": info.get("team_id"),
        "user": info.get("user"),
        "user_id": info.get("user_id"),
        "bot_id": info.get("bot_id"),
        "url": info.get("url"),
        "scopes": list(info.get("_oauth_scopes") or []),
    }


def build_slack_auth_url(state: str, *, redirect_uri: str) -> str:
    if not settings.slack_client_id or not settings.slack_client_secret:
        raise ProviderRejected(
            "SLACK_CLIENT_ID and SLACK_CLIENT_SECRET must be set to use Slack OAuth."
        )
    return f"{SLACK_AUTH_URL}?{urlencode({'client_id': settings.slack_client_id, 'scope': ','.join(SLACK_BOT_SCOPES), 'redirect_uri': redirect_uri, 'state': state})}"


def exchange_slack_code(code: str, *, redirect_uri: str) -> dict[str, Any]:
    if not settings.slack_client_id or not settings.slack_client_secret:
        raise ProviderRejected("SLACK_CLIENT_ID and SLACK_CLIENT_SECRET are not configured")
    with _CLIENT_FACTORY() as client:
        resp = client.post(
            f"{SLACK_API_BASE}/oauth.v2.access",
            data={
                "client_id": settings.slack_client_id,
                "client_secret": settings.slack_client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
            },
        )
    data = resp.json() or {}
    if resp.status_code >= 400 or not data.get("ok"):
        raise ProviderRejected(f"Slack OAuth exchange failed: {data.get('error') or resp.text[:200]}")
    return data


def verify_slack_webhook_signature(
    *,
    body_bytes: bytes,
    timestamp: str | None,
    signature: str | None,
) -> bool:
    secret = settings.slack_signing_secret.strip()
    if not secret:
        return True
    if not timestamp or not signature:
        return False
    try:
        if abs(int(time.time()) - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    basestring = b"v0:" + timestamp.encode("utf-8") + b":" + body_bytes
    digest = hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v0={digest}", signature)


def _strip_thread_ts(raw_thread: str | None) -> str | None:
    if not raw_thread:
        return None
    text = str(raw_thread).strip()
    if text.startswith("slack:"):
        parts = text.split(":")
        if len(parts) >= 3:
            return parts[-1]
    return text


def _slack_ts_to_iso(ts: str | None) -> str:
    if not ts:
        return datetime.now(timezone.utc).isoformat()
    try:
        epoch = float(str(ts).split(".")[0])
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
    except ValueError:
        return datetime.now(timezone.utc).isoformat()


def _resolve_channel_id(token: str, channel_ref: str) -> str:
    ref = str(channel_ref).strip()
    if re.fullmatch(r"[CGD][A-Z0-9]{6,}", ref):
        return ref
    if re.fullmatch(r"[UW][A-Z0-9]{6,}", ref):
        opened = _slack_api(
            "conversations.open",
            token=token,
            http_method="POST",
            json_body={"users": ref},
        )
        cid = str((opened.get("channel") or {}).get("id") or "")
        if cid:
            return cid
        raise ProviderRejected(f"Could not open Slack DM with user {ref}")
    if ref.startswith("@"):
        target_handle = ref[1:].lower()
        try:
            users_resp = _slack_api("users.list", token=token, params={"limit": 200})
            for member in users_resp.get("members") or []:
                uname = str(member.get("name") or "").lower()
                dname = str((member.get("profile") or {}).get("display_name") or "").lower()
                if uname == target_handle or dname == target_handle:
                    uid = str(member.get("id") or "")
                    if uid:
                        return _resolve_channel_id(token, uid)
        except ProviderRejected:
            pass
    target = ref.lstrip("#").lower()
    data = _slack_api(
        "conversations.list",
        token=token,
        params={"types": "public_channel,private_channel,im,mpim", "exclude_archived": "true", "limit": 200},
    )
    for ch in data.get("channels") or []:
        name = str(ch.get("name") or "").lower()
        cid = str(ch.get("id") or "")
        if cid and (name == target or cid.lower() == target):
            return cid
    raise ProviderRejected(f"Slack channel not found: {channel_ref}")


class LiveSlackAdapter(SlackAdapter):
    """Real Slack Web API adapter supporting chat.postMessage and verification reads."""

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
            raise ProviderRejected(f"slack cannot perform {kind}")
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

        all_tokens = _candidate_slack_tokens(self.user_id)
        bot_tokens = [tok for tok in all_tokens if not tok.startswith("xoxp-")]
        user_tokens = [tok for tok in all_tokens if tok.startswith("xoxp-")]

        as_bot = bool(normalized.get("as_bot"))
        via_bot = normalized.get("via_bot")
        slack_user_id = str(normalized.get("slack_user_id") or "").strip()

        if as_bot:
            if not bot_tokens:
                raise ProviderRejected(
                    "SLACK_BOT_TOKEN ('xoxb-...') is required to send messages as the Slack bot."
                )
            tokens = bot_tokens
        elif str(normalized["channel"]).startswith("D") and via_bot is False and user_tokens:
            # Personal 1:1 DM: reply in-thread with user token first, then fall back to bot DM if needed.
            tokens = user_tokens + bot_tokens
        else:
            # Channels, bot DMs, user IDs, and direct messages: prefer bot token first so @nightowl bot sends.
            tokens = bot_tokens + user_tokens

        thread_ts = _strip_thread_ts(normalized.get("thread_ts"))
        last_err: ProviderRejected | None = None
        resp: dict[str, Any] = {}
        channel_id = str(normalized["channel"])
        used_bot_token = False

        for tok in tokens:
            is_user_tok = tok.startswith("xoxp-")
            try:
                channel_id = _resolve_channel_id(tok, str(normalized["channel"]))
                body: dict[str, Any] = {
                    "channel": channel_id,
                    "text": normalized["text"],
                }
                if thread_ts:
                    body["thread_ts"] = thread_ts
                resp = _slack_api("chat.postMessage", token=tok, http_method="POST", json_body=body)
                used_bot_token = not is_user_tok
                last_err = None
                break
            except ProviderRejected as exc:
                err_text = str(exc)
                if (
                    not is_user_tok
                    and slack_user_id
                    and any(code in err_text for code in ("channel_not_found", "not_in_channel"))
                ):
                    try:
                        channel_id = _resolve_channel_id(tok, slack_user_id)
                        dm_body: dict[str, Any] = {
                            "channel": channel_id,
                            "text": normalized["text"],
                        }
                        if channel_id == str(normalized["channel"]) and thread_ts:
                            dm_body["thread_ts"] = thread_ts
                        resp = _slack_api("chat.postMessage", token=tok, http_method="POST", json_body=dm_body)
                        used_bot_token = True
                        last_err = None
                        break
                    except ProviderRejected as dm_exc:
                        last_err = dm_exc
                        continue
                last_err = exc
                continue
        if last_err is not None:
            if as_bot and any(code in str(last_err) for code in ("missing_scope", "channel_not_found", "not_in_channel")):
                raise ProviderRejected(
                    f"{last_err}. To send DMs directly as @nightowl Bot, add `im:write` (and `im:read`/`im:history`) Bot Token Scopes and reinstall the Slack app — or uncheck 'Send as @nightowl Bot' to reply via your Slack account."
                ) from last_err
            raise last_err

        msg_ts = str(resp.get("ts") or "")
        posted_channel = str(resp.get("channel") or channel_id)
        composite_id = f"{posted_channel}:{msg_ts}" if msg_ts else external_id
        stored = {
            "channel": posted_channel,
            "text": normalized["text"],
            "thread_ts": (thread_ts if posted_channel == str(normalized["channel"]) else None) or msg_ts,
            "ts": msg_ts,
            "sent_as": "bot" if used_bot_token else "user",
        }
        record_live_effect(self.provider, kind, composite_id, idempotency_key, stored)
        return ExternalEffect(
            provider=self.provider,
            kind=kind,
            external_id=composite_id,
            applied=True,
            detail=stored,
        )

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        if ":" not in external_id:
            return super().read(kind, external_id)
        channel_id, ts = external_id.split(":", 1)
        tokens = _candidate_slack_tokens(self.user_id)
        messages: list[dict[str, Any]] = []
        for tok in tokens:
            try:
                data = _slack_api(
                    "conversations.replies",
                    token=tok,
                    params={"channel": channel_id, "ts": ts, "inclusive": "true", "limit": 5},
                )
                messages = data.get("messages") or []
            except ProviderRejected:
                messages = []

            if not messages:
                try:
                    hist = _slack_api(
                        "conversations.history",
                        token=tok,
                        params={
                            "channel": channel_id,
                            "oldest": ts,
                            "latest": ts,
                            "inclusive": "true",
                            "limit": 3,
                        },
                    )
                    messages = hist.get("messages") or []
                except ProviderRejected:
                    messages = []

            if any(str(m.get("ts") or "") == ts for m in messages):
                break

        match = next((m for m in messages if str(m.get("ts") or "") == ts), None)
        if not match:
            return None
        return {
            "external_id": external_id,
            "payload": {
                "channel": channel_id,
                "text": str(match.get("text") or ""),
                "thread_ts": match.get("thread_ts") or ts,
            },
        }


# --------------------------------------------------------------------------
# Inbound Slack sync & event normalization
# --------------------------------------------------------------------------
def _lookup_slack_user(
    bot_token: str,
    slack_user_id: str | None,
    cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if not slack_user_id:
        return {}
    if slack_user_id in cache:
        return cache[slack_user_id]
    if "_no_users_read" in cache:
        info = {"id": slack_user_id, "name": slack_user_id, "handle": slack_user_id, "email": None}
        cache[slack_user_id] = info
        return info
    try:
        res = _slack_api("users.info", token=bot_token, params={"user": slack_user_id})
        user_obj = res.get("user") or {}
    except ProviderRejected as exc:
        if "missing_scope" in str(exc):
            cache["_no_users_read"] = {"disabled": True}
        user_obj = {}
    profile = user_obj.get("profile") or {}
    info = {
        "id": slack_user_id,
        "name": str(profile.get("real_name") or profile.get("display_name") or user_obj.get("name") or slack_user_id),
        "handle": f"@{user_obj.get('name')}" if user_obj.get("name") else slack_user_id,
        "email": profile.get("email"),
    }
    cache[slack_user_id] = info
    return info


def _clean_slack_text(
    text: str,
    *,
    bot_token: str,
    user_cache: dict[str, dict[str, Any]],
) -> str:
    def _sub_user(match: re.Match[str]) -> str:
        uid = match.group(1)
        fallback = match.group(2)
        info = _lookup_slack_user(bot_token, uid, user_cache)
        label = info.get("name") or fallback or uid
        return f"@{label}"

    cleaned = _USER_MENTION_RE.sub(_sub_user, text or "")
    cleaned = _CHANNEL_MENTION_RE.sub(lambda m: f"#{m.group(2) or m.group(1)}", cleaned)
    cleaned = _LINK_RE.sub(lambda m: m.group(2), cleaned)
    return cleaned


def ingest_slack_event_payload(
    db: Session,
    user: User,
    slack_event: dict[str, Any],
    *,
    bot_token: str,
    channel_id: str | None = None,
    channel_label: str | None = None,
    bot_user_id: str | None = None,
    user_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[Event | None, bool]:
    """Ingest a single Slack message or app_mention event safely into NightOwl."""
    from app.events.ingest import ingest

    subtype = str(slack_event.get("subtype") or "")
    if subtype in _IGNORED_SUBTYPES or slack_event.get("bot_id"):
        return None, False

    sender_id = str(slack_event.get("user") or "")
    if bot_user_id and sender_id == bot_user_id:
        return None, False

    cid = str(channel_id or slack_event.get("channel") or "").strip()
    ts = str(slack_event.get("ts") or "").strip()
    raw_text = str(slack_event.get("text") or "").strip()
    if not cid or not ts or not raw_text:
        return None, False

    cache = user_cache if user_cache is not None else {}
    sender_info = _lookup_slack_user(bot_token, sender_id, cache)
    readable_text = _clean_slack_text(raw_text, bot_token=bot_token, user_cache=cache)
    root_ts = str(slack_event.get("thread_ts") or ts)

    label = channel_label or (f"DM · {sender_info.get('name') or sender_id}" if cid.startswith("D") else cid)
    subject_label = label if label.startswith(("#", "DM")) else f"#{label}"

    return ingest(
        db,
        user,
        source="slack",
        payload={
            "id": f"{cid}:{ts}",
            "channel": subject_label,
            "channel_id": cid,
            "user": sender_info.get("email") or sender_info.get("handle") or sender_id,
            "from_name": sender_info.get("name"),
            "slack_user_id": sender_id,
            "via_bot": not str(bot_token or "").startswith("xoxp-"),
            "ts": _slack_ts_to_iso(ts),
            "raw_ts": ts,
            "thread_ts": f"slack:{cid}:{root_ts}",
            "root_ts": root_ts,
            "text": readable_text,
        },
    )


def _list_accessible_channels(
    bot_token: str,
    *,
    known_cursor_ids: list[str],
) -> tuple[list[dict[str, Any]], str | None]:
    """List Slack channels tolerating partial OAuth scopes (e.g. only channels:read or only known channel IDs)."""
    try:
        resp = _slack_api(
            "conversations.list",
            token=bot_token,
            params={
                "types": "public_channel,private_channel,im,mpim",
                "exclude_archived": "true",
                "limit": 80,
            },
        )
        return list(resp.get("channels") or []), None
    except ProviderRejected as exc:
        if "missing_scope" not in str(exc):
            raise

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ch_type in ("public_channel", "private_channel", "im", "mpim"):
        try:
            resp = _slack_api(
                "conversations.list",
                token=bot_token,
                params={"types": ch_type, "exclude_archived": "true", "limit": 80},
            )
            for ch in resp.get("channels") or []:
                cid = str(ch.get("id") or "")
                if cid and cid not in seen:
                    seen.add(cid)
                    collected.append(ch)
        except ProviderRejected as exc:
            if "missing_scope" not in str(exc):
                raise

    if collected:
        return collected, None

    # Fallback when channels:read isn't granted: check explicit channel IDs (from SLACK_SYNC_CHANNELS or Socket Mode history).
    fallback_ids = [
        extracted
        for ref in [*settings.slack_sync_channels, *known_cursor_ids]
        if (extracted := _extract_channel_id_ref(ref)) is not None
    ]
    for cid in dict.fromkeys(fallback_ids):
        collected.append({"id": cid, "name": cid, "is_member": True})
    if collected:
        return collected, None

    return [], (
        "Slack is authenticated, but listing channels & DMs requires `channels:read` and `im:read`/`im:history` bot scopes "
        "(for bot DMs & channels) or `SLACK_USER_TOKEN` (`xoxp-...`) in `.env` (for personal 1:1 DMs)."
    )


def _extract_channel_id_ref(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    if re.fullmatch(r"[CGDW][A-Z0-9]{6,}", text):
        return text
    m = re.search(r"(?:/archives/|/)([CGDW][A-Z0-9]{6,})(?:[/?#]|$)", text)
    return m.group(1) if m else None


def _poll_token_channels(
    db: Session,
    user: User,
    *,
    token: str,
    own_user_id: str,
    known_cids: set[str],
    cursors: dict[str, str],
    user_cache: dict[str, dict[str, Any]],
    max_channels: int,
    limit_per_channel: int,
    default_oldest: str,
    skipped_notes: list[str],
) -> tuple[int, int, int, int, str | None]:
    """Poll conversations accessible to one Slack token (bot or optional user token)."""
    all_channels, scope_warning = _list_accessible_channels(
        token,
        known_cursor_ids=list(cursors.keys()),
    )
    allow_filter: set[str] = set()
    for raw_ref in settings.slack_sync_channels:
        extracted = _extract_channel_id_ref(raw_ref)
        allow_filter.add((extracted or raw_ref).lstrip("#").lower())

    target_channels: list[dict[str, Any]] = []
    for ch in all_channels:
        cid = str(ch.get("id") or "")
        cname = str(ch.get("name") or cid).lower()
        if not cid or cid in known_cids:
            continue
        if allow_filter:
            if cid.lower() in allow_filter or cname in allow_filter:
                target_channels.append(ch)
        elif ch.get("is_member") or ch.get("is_im") or ch.get("is_mpim"):
            target_channels.append(ch)
        if len(target_channels) >= max_channels:
            break

    checked = 0
    fetched = 0
    ingested = 0
    for ch in target_channels:
        cid = str(ch["id"])
        if ch.get("is_im"):
            partner = _lookup_slack_user(token, str(ch.get("user") or ""), user_cache)
            cname = f"DM · {partner['name']}" if partner.get("name") else "DM"
        else:
            cname = str(ch.get("name") or cid)
        oldest = cursors.get(cid, default_oldest)
        try:
            hist = _slack_api(
                "conversations.history",
                token=token,
                params={
                    "channel": cid,
                    "oldest": oldest,
                    "inclusive": "false" if cid in cursors else "true",
                    "limit": limit_per_channel,
                },
            )
        except ProviderRejected as exc:
            err_msg = str(exc)
            if any(code in err_msg for code in ("missing_scope", "not_in_channel", "channel_not_found")):
                code = next(c for c in ("missing_scope", "not_in_channel", "channel_not_found") if c in err_msg)
                skipped_notes.append(f"{cid} ({code})")
                continue
            raise
        checked += 1
        known_cids.add(cid)
        msgs = list(reversed(hist.get("messages") or []))
        fetched += len(msgs)
        newest_ts = cursors.get(cid)
        for msg in msgs:
            ts = str(msg.get("ts") or "")
            if ts and (not newest_ts or float(ts) > float(newest_ts)):
                newest_ts = ts
            _, created = ingest_slack_event_payload(
                db,
                user,
                msg,
                bot_token=token,
                channel_id=cid,
                channel_label=cname,
                bot_user_id=own_user_id,
                user_cache=user_cache,
            )
            if created:
                ingested += 1
        if newest_ts:
            cursors[cid] = newest_ts

    return checked, len(all_channels), fetched, ingested, scope_warning


def sync_slack_messages(
    db: Session,
    user: User,
    *,
    max_channels: int = 10,
    limit_per_channel: int = 20,
    process: bool = True,
) -> dict[str, Any]:
    """Pull recent messages from joined Slack channels/DMs (plus optional user-token 1:1 DMs)."""
    from app.orchestrator import Orchestrator

    tokens = _candidate_slack_tokens(user.id)
    primary_auth = verify_slack_connection(bot_token=tokens[0], user_id=user.id)
    team_label = str(primary_auth.get("url") or primary_auth.get("team") or "slack").replace("https://", "").rstrip("/")

    slack_conn = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id,
            Integration.provider == "slack",
        )
    )
    cursors: dict[str, str] = {}
    if slack_conn and slack_conn.sync_cursor:
        try:
            parsed_cursor = json.loads(slack_conn.sync_cursor)
            if isinstance(parsed_cursor, dict) and isinstance(parsed_cursor.get("cursors"), dict):
                cursors = {str(k): str(v) for k, v in parsed_cursor["cursors"].items()}
        except ValueError:
            cursors = {}

    default_oldest = f"{max(0.0, time.time() - 7 * 86400):.6f}"
    user_cache: dict[str, dict[str, Any]] = {}
    seen_cids: set[str] = set()
    total_checked = 0
    total_listed = 0
    total_fetched = 0
    total_ingested = 0
    warnings: list[str] = []
    skipped_notes: list[str] = []
    granted_scopes: list[str] = list(primary_auth.get("scopes") or [])

    for idx, tok in enumerate(tokens):
        auth_info = primary_auth if idx == 0 else verify_slack_connection(bot_token=tok, user_id=user.id)
        if idx > 0:
            for sc in auth_info.get("scopes") or []:
                if sc not in granted_scopes:
                    granted_scopes.append(sc)
        own_uid = str(auth_info.get("user_id") or "")
        ch_checked, ch_listed, ch_fetched, ch_ingested, warn = _poll_token_channels(
            db,
            user,
            token=tok,
            own_user_id=own_uid,
            known_cids=seen_cids,
            cursors=cursors,
            user_cache=user_cache,
            max_channels=max_channels,
            limit_per_channel=limit_per_channel,
            default_oldest=default_oldest,
            skipped_notes=skipped_notes,
        )
        total_checked += ch_checked
        total_listed += ch_listed
        total_fetched += ch_fetched
        total_ingested += ch_ingested
        if warn and ch_checked == 0:
            warnings.append(warn)

    scope_warning: str | None = None
    if total_checked == 0 and skipped_notes:
        scope_warning = (
            f"Slack could not read channel(s): {', '.join(skipped_notes)}. "
            "Check that @nightowl is invited (/invite @nightowl), the ID starts with C/G/D (not a workspace T... or user U... ID), "
            "and for private channels or DMs add `groups:history` / `im:history` (or `SLACK_USER_TOKEN`)."
        )
    elif total_checked == 0 and warnings:
        scopes_str = ", ".join(granted_scopes) if granted_scopes else "none reported"
        user_tok_state = "loaded" if settings.slack_user_token.strip() else "not set"
        scope_warning = (
            f"{warnings[0]} (Active token scopes: [{scopes_str}]; SLACK_USER_TOKEN: {user_tok_state}. Reinstall the Slack app after adding scopes.)"
        )
    elif total_checked == 0 and total_listed > 0:
        scope_warning = (
            f"Slack listed {total_listed} channel(s) on {team_label}, but @nightowl is not in any channel or DM yet. Run /invite @nightowl in a channel, DM the bot, or add SLACK_USER_TOKEN for personal 1:1 DMs."
        )

    now = datetime.now(timezone.utc)
    if slack_conn is None:
        slack_conn = Integration(user_id=user.id, provider="slack")
        db.add(slack_conn)
    slack_conn.account_email = team_label
    slack_conn.scopes = granted_scopes or list(SLACK_BOT_SCOPES)
    slack_conn.status = C.INTEGRATION_CONNECTED
    slack_conn.mode = "live"
    slack_conn.health_note = scope_warning or ("Socket Mode enabled" if settings.slack_app_token.strip() else None)
    slack_conn.last_sync_at = now
    slack_conn.sync_cursor = json.dumps({"cursors": cursors})
    db.commit()

    processed = 0
    if process and total_ingested > 0:
        results = Orchestrator(db, user).process_pending(limit=max(10, total_ingested))
        processed = len(results)

    return {
        "channels_checked": total_checked,
        "fetched": total_fetched,
        "new_events": total_ingested,
        "processed": processed,
        "team": team_label,
        "scopes": granted_scopes,
        **({"warning": scope_warning} if scope_warning else {}),
    }


def process_slack_socket_frame(frame: dict[str, Any]) -> int:
    """Handle one Slack Socket Mode payload frame synchronously inside a worker thread."""
    from app.orchestrator import Orchestrator

    if frame.get("type") != "events_api":
        return 0
    envelope_payload = frame.get("payload") or {}
    event_data = envelope_payload.get("event") or {}
    if event_data.get("type") not in ("message", "app_mention"):
        return 0

    with SessionLocal() as db:
        user = db.scalar(select(User))
        if not user or kill_switch_active(user, db):
            return 0
        try:
            bot_token, _ = _load_slack_tokens(user.id)
        except ProviderRejected:
            return 0
        bot_user_id = None
        for auth in envelope_payload.get("authorizations") or []:
            if auth.get("user_id"):
                bot_user_id = str(auth["user_id"])
                break

        _ev, created = ingest_slack_event_payload(
            db,
            user,
            event_data,
            bot_token=bot_token,
            bot_user_id=bot_user_id,
        )
        cid = str(event_data.get("channel") or "").strip()
        ts = str(event_data.get("ts") or "").strip()
        if cid and ts:
            slack_conn = db.scalar(
                select(Integration).where(
                    Integration.user_id == user.id,
                    Integration.provider == "slack",
                )
            )
            if slack_conn:
                cursors: dict[str, str] = {}
                if slack_conn.sync_cursor:
                    try:
                        parsed = json.loads(slack_conn.sync_cursor)
                        if isinstance(parsed, dict) and isinstance(parsed.get("cursors"), dict):
                            cursors = {str(k): str(v) for k, v in parsed["cursors"].items()}
                    except ValueError:
                        cursors = {}
                cursors[cid] = ts
                slack_conn.sync_cursor = json.dumps({"cursors": cursors})
                slack_conn.last_sync_at = datetime.now(timezone.utc)
        db.commit()
        if not created:
            return 0
        Orchestrator(db, user).process_pending(limit=5)
        return 1


async def run_slack_socket_mode(stop_event: asyncio.Event) -> None:
    """Listen for real-time Slack Socket Mode events when SLACK_APP_TOKEN is configured."""
    import websockets

    backoff = 2.0
    while not stop_event.is_set():
        app_token = settings.slack_app_token.strip()
        if not app_token or not settings.slack_bot_token.strip() or settings.integration_mode != "live":
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                continue
            break

        try:
            conn_info = await asyncio.to_thread(
                _slack_api,
                "apps.connections.open",
                token=app_token,
                http_method="POST",
            )
            wss_url = str(conn_info.get("url") or "")
            if not wss_url:
                raise ProviderRejected("apps.connections.open returned no WebSocket URL")
            log.info("Slack Socket Mode connected")
            backoff = 2.0

            async with websockets.connect(wss_url) as ws:
                while not stop_event.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=20.0)
                    except asyncio.TimeoutError:
                        continue
                    frame = json.loads(raw) if isinstance(raw, str) else {}
                    envelope_id = frame.get("envelope_id")
                    if envelope_id:
                        await ws.send(json.dumps({"envelope_id": envelope_id}))
                    if frame.get("type") == "disconnect":
                        break
                    if frame.get("type") == "events_api":
                        await asyncio.to_thread(process_slack_socket_frame, frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Slack Socket Mode reconnecting after error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2.0, 60.0)
