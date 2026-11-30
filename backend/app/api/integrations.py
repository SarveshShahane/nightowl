"""Integration health, Google OAuth flow, inbox sync, and fault injection."""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, execution_engine
from app.api.schemas import FaultInjection, GitHubPRDecisionRequest, SlackSendRequest
from app.api.serializers import action_out, integration_out
from app.core import constants as C
from app.core.config.settings import settings
from app.core.control import kill_switch_active
from app.core.security.crypto import decrypt_token, encrypt_token
from app.db.models import Approval, Conversation, Integration, Message, User
from app.db.session import get_db
from app.execution.engine import ExecutionEngine, ExecutionError
from app.integrations.base import PROVIDER_CAPABILITIES, ProviderError
from app.integrations.github_live import (
    GITHUB_SCOPES,
    has_github_credentials,
    ingest_github_webhook_payload,
    reconcile_pr_decision_state,
    sync_github_activity,
    verify_github_connection,
    verify_github_webhook_signature,
)
from app.integrations.google_live import (
    GOOGLE_SCOPES,
    build_google_auth_url,
    create_oauth_state,
    exchange_code_for_tokens,
    fetch_google_userinfo,
    fetch_primary_calendar_timezone,
    refresh_access_token,
    sync_google_inbox,
    verify_oauth_state,
)
from app.integrations.mock import MockProviderState
from app.integrations.slack_live import (
    SLACK_BOT_SCOPES,
    build_slack_auth_url,
    exchange_slack_code,
    has_slack_credentials,
    ingest_slack_event_payload,
    sync_slack_messages,
    verify_slack_connection,
    verify_slack_webhook_signature,
)
from app.observability import audit

router = APIRouter(tags=["integrations"])


def _sync_google_integration_mode(db: Session, user: User) -> list[Integration]:
    """Keep all Integration rows aligned with live vs mock runtime configuration."""
    settings.reload_integration_env()
    rows = list(
        db.scalars(
            select(Integration)
            .where(Integration.user_id == user.id)
            .order_by(Integration.provider)
        )
    )
    if settings.integration_mode == "live":
        changed = False
        for row in rows:
            if row.provider in ("gmail", "google_calendar"):
                if row.mode != "live":
                    row.mode = "live"
                    changed = True
                if not row.encrypted_refresh_token and row.status == C.INTEGRATION_CONNECTED:
                    row.status = C.INTEGRATION_DISCONNECTED
                    row.health_note = (
                        "Connect your Google account via OAuth to enable live Gmail & Calendar."
                    )
                    changed = True
            elif row.provider == "slack":
                if row.mode != "live":
                    row.mode = "live"
                    changed = True
                if has_slack_credentials(db, user.id):
                    if row.account_email == "northwind.slack.com":
                        row.account_email = "Slack bot configured (live)"
                        changed = True
                    if row.status == C.INTEGRATION_DISCONNECTED and row.health_note != "Disconnected by user.":
                        row.status = C.INTEGRATION_CONNECTED
                        changed = True
                    if settings.slack_app_token.strip() and not row.health_note:
                        row.health_note = "Socket Mode enabled · ready to sync"
                        changed = True
                elif row.status != C.INTEGRATION_DISCONNECTED:
                    row.status = C.INTEGRATION_DISCONNECTED
                    row.health_note = "Add SLACK_BOT_TOKEN to backend/app/.env to enable live Slack."
                    changed = True
            elif row.provider == "github":
                if row.mode != "live":
                    row.mode = "live"
                    changed = True
                if has_github_credentials(db, user.id):
                    if row.account_email == "northwind-labs":
                        row.account_email = "GitHub PAT configured (live)"
                        row.status = C.INTEGRATION_CONNECTED
                        row.health_note = "Live token configured · click Sync GitHub to verify"
                        changed = True
                elif row.status != C.INTEGRATION_DISCONNECTED:
                    row.status = C.INTEGRATION_DISCONNECTED
                    row.health_note = "Add GITHUB_TOKEN to backend/app/.env to enable live GitHub."
                    changed = True
        if changed:
            db.commit()
    return rows


@router.get("/integrations")
def list_integrations(db: Session = Depends(get_db), user: User = Depends(current_user)):
    integrations = _sync_google_integration_mode(db, user)
    return {"integrations": [integration_out(integration) for integration in integrations]}


@router.get("/auth/google/connect")
def google_oauth_connect(
    redirect: bool = False,
    user: User = Depends(current_user),
):
    """Return or redirect to Google's OAuth consent screen for Gmail + Calendar."""
    try:
        state = create_oauth_state(user.id)
        auth_url = build_google_auth_url(state)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if redirect:
        return RedirectResponse(auth_url)
    return {
        "auth_url": auth_url,
        "redirect_uri": settings.google_redirect_uri,
        "scopes": GOOGLE_SCOPES,
    }


@router.get("/auth/google/callback")
def google_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    format: str | None = None,
    db: Session = Depends(get_db),
):
    """Handle Google OAuth callback, encrypt refresh token, and mark Gmail + Calendar connected."""
    base_ui = settings.frontend_url.rstrip("/")

    if error:
        if format == "json":
            raise HTTPException(status_code=400, detail=f"Google OAuth declined: {error}")
        return RedirectResponse(f"{base_ui}/?view=activity&google_error={quote(error)}")

    user_id = verify_oauth_state(state or "")
    if not user_id or not code:
        raise HTTPException(status_code=400, detail="Invalid or expired Google OAuth state")

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        tokens = exchange_code_for_tokens(code)
        access_token = tokens.get("access_token")
        if not access_token:
            raise HTTPException(status_code=400, detail="Google did not return an access_token")
        profile = fetch_google_userinfo(access_token)
    except ProviderError as exc:
        if format == "json":
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(f"{base_ui}/?view=activity&google_error={quote(str(exc))}")

    email = str(profile.get("email") or user.email).lower()
    raw_refresh = tokens.get("refresh_token")

    existing_rows = {
        row.provider: row
        for row in db.scalars(
            select(Integration).where(
                Integration.user_id == user.id,
                Integration.provider.in_(["gmail", "google_calendar"]),
            )
        )
    }

    encrypted_token = encrypt_token(raw_refresh) if raw_refresh else None
    if not encrypted_token:
        for row in existing_rows.values():
            if row.encrypted_refresh_token:
                encrypted_token = row.encrypted_refresh_token
                break
    if not encrypted_token:
        msg = "Google did not return a refresh_token. Retry consent with prompt=consent."
        if format == "json":
            raise HTTPException(status_code=400, detail=msg)
        return RedirectResponse(f"{base_ui}/?view=activity&google_error={quote(msg)}")

    now = datetime.now(timezone.utc)
    scopes = (
        str(tokens.get("scope")).split()
        if tokens.get("scope")
        else list(GOOGLE_SCOPES)
    )
    updated: list[Integration] = []
    for provider in ("gmail", "google_calendar"):
        row = existing_rows.get(provider)
        if row is None:
            row = Integration(user_id=user.id, provider=provider)
            db.add(row)
        row.account_email = email
        row.scopes = scopes
        row.status = C.INTEGRATION_CONNECTED
        row.mode = "live"
        row.encrypted_refresh_token = encrypted_token
        row.health_note = None
        row.last_sync_at = now
        updated.append(row)

    effective_refresh = decrypt_token(encrypted_token)
    if effective_refresh:
        cal_tz = fetch_primary_calendar_timezone(effective_refresh)
        if cal_tz and cal_tz != "UTC" and user.timezone == settings.demo_timezone:
            user.timezone = cal_tz

    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        f"Connected Google account {email} (Gmail & Calendar)",
        detail={"account_email": email, "scopes": scopes},
        actor="user",
    )
    db.commit()

    if format == "json":
        return {
            "connected": True,
            "account_email": email,
            "integrations": [integration_out(row) for row in updated],
        }
    return RedirectResponse(f"{base_ui}/?view=activity&google=connected")


@router.get("/integrations/google/status")
def google_status(
    verify: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows = {
        row.provider: row
        for row in _sync_google_integration_mode(db, user)
        if row.provider in ("gmail", "google_calendar")
    }
    token_present = any(bool(row.encrypted_refresh_token) for row in rows.values())
    token_valid: bool | None = None
    verify_error: str | None = None
    if verify and token_present:
        for row in rows.values():
            if row.encrypted_refresh_token:
                raw = decrypt_token(row.encrypted_refresh_token)
                if raw:
                    try:
                        refresh_access_token(raw, force=True)
                        token_valid = True
                    except ProviderError as exc:
                        token_valid = False
                        verify_error = str(exc)
                break

    account = next((r.account_email for r in rows.values() if r.account_email), None)
    return {
        "integration_mode": settings.integration_mode,
        "sync_interval_minutes": settings.gmail_sync_interval_minutes,
        "has_client_credentials": bool(settings.google_client_id and settings.google_client_secret),
        "redirect_uri": settings.google_redirect_uri,
        "oauth_connected": token_present,
        "account_email": account,
        "token_valid": token_valid,
        "verify_error": verify_error,
        "integrations": [integration_out(row) for row in rows.values()],
    }


@router.post("/integrations/google/sync")
def sync_google(
    max_results: int = 10,
    query: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="Kill switch is active; inbox sync paused")
    if settings.integration_mode != "live":
        raise HTTPException(
            status_code=400,
            detail="Google inbox sync requires INTEGRATION_MODE=live",
        )
    try:
        return sync_google_inbox(
            db,
            user,
            max_results=max(1, min(max_results, 25)),
            process=True,
            query=query,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/integrations/google/disconnect")
def disconnect_google(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = list(
        db.scalars(
            select(Integration).where(
                Integration.user_id == user.id,
                Integration.provider.in_(["gmail", "google_calendar"]),
            )
        )
    )
    for row in rows:
        row.encrypted_refresh_token = None
        row.sync_cursor = None
        row.status = C.INTEGRATION_DISCONNECTED
        row.health_note = "Disconnected by user."
    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        "Disconnected Google integrations (Gmail & Calendar)",
        actor="user",
    )
    db.commit()
    return {"disconnected": True, "integrations": [integration_out(r) for r in rows]}


@router.get("/auth/slack/connect")
def slack_oauth_connect(
    request: Request,
    redirect: bool = False,
    user: User = Depends(current_user),
):
    """Return or redirect to Slack OAuth consent screen when SLACK_CLIENT_ID is configured."""
    redirect_uri = str(request.url_for("slack_oauth_callback"))
    try:
        state = create_oauth_state(user.id)
        auth_url = build_slack_auth_url(state, redirect_uri=redirect_uri)
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if redirect:
        return RedirectResponse(auth_url)
    return {"auth_url": auth_url, "redirect_uri": redirect_uri, "scopes": SLACK_BOT_SCOPES}


@router.get("/auth/slack/callback")
def slack_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    format: str | None = None,
    db: Session = Depends(get_db),
):
    base_ui = settings.frontend_url.rstrip("/")
    if error:
        if format == "json":
            raise HTTPException(status_code=400, detail=f"Slack OAuth declined: {error}")
        return RedirectResponse(f"{base_ui}/?view=activity&slack_error={quote(error)}")

    user_id = verify_oauth_state(state or "")
    if not user_id or not code:
        raise HTTPException(status_code=400, detail="Invalid or expired Slack OAuth state")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        redirect_uri = str(request.url_for("slack_oauth_callback"))
        data = exchange_slack_code(code, redirect_uri=redirect_uri)
        bot_token = str(data.get("access_token") or "")
        if not bot_token:
            raise HTTPException(status_code=400, detail="Slack did not return a bot access_token")
        team_name = str(((data.get("team") or {}).get("name")) or "slack")
    except ProviderError as exc:
        if format == "json":
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(f"{base_ui}/?view=activity&slack_error={quote(str(exc))}")

    row = db.scalar(
        select(Integration).where(Integration.user_id == user.id, Integration.provider == "slack")
    )
    if row is None:
        row = Integration(user_id=user.id, provider="slack")
        db.add(row)
    row.account_email = team_name
    row.scopes = list(SLACK_BOT_SCOPES)
    row.status = C.INTEGRATION_CONNECTED
    row.mode = "live"
    row.encrypted_refresh_token = encrypt_token(bot_token)
    row.health_note = None
    row.last_sync_at = datetime.now(timezone.utc)
    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        f"Connected Slack workspace {team_name}",
        detail={"team": team_name},
        actor="user",
    )
    db.commit()
    if format == "json":
        return {"connected": True, "integration": integration_out(row)}
    return RedirectResponse(f"{base_ui}/?view=activity&slack=connected")


@router.get("/integrations/slack/status")
def slack_status(
    verify: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows = _sync_google_integration_mode(db, user)
    row = next((r for r in rows if r.provider == "slack"), None)
    token_present = has_slack_credentials(db, user.id)
    token_valid: bool | None = None
    verify_error: str | None = None
    workspace_info: dict[str, object] | None = None
    if verify and token_present:
        try:
            workspace_info = verify_slack_connection(user_id=user.id)
            token_valid = True
            if row:
                team_label = str(workspace_info.get("url") or workspace_info.get("team") or "").replace("https://", "").rstrip("/")
                if team_label:
                    row.account_email = team_label
                row.status = C.INTEGRATION_CONNECTED
                row.mode = "live"
                row.health_note = "Socket Mode enabled" if settings.slack_app_token.strip() else None
                row.last_sync_at = datetime.now(timezone.utc)
                db.commit()
        except ProviderError as exc:
            token_valid = False
            verify_error = str(exc)
    return {
        "integration_mode": settings.integration_mode,
        "token_configured": token_present,
        "socket_mode_configured": bool(settings.slack_app_token.strip()),
        "token_valid": token_valid,
        "verify_error": verify_error,
        "workspace": workspace_info,
        "integration": integration_out(row) if row else None,
    }


@router.post("/integrations/slack/sync")
def sync_slack(
    max_channels: int = 10,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="Kill switch is active; Slack sync paused")
    if settings.integration_mode != "live":
        raise HTTPException(status_code=400, detail="Slack sync requires INTEGRATION_MODE=live")
    try:
        return sync_slack_messages(
            db,
            user,
            max_channels=max(1, min(max_channels, 25)),
            limit_per_channel=max(1, min(limit, 50)),
            process=True,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/integrations/slack/send")
def send_slack_message(
    body: SlackSendRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    engine: ExecutionEngine = Depends(execution_engine),
):
    """Send a Slack DM/channel message (as the @nightowl bot or user) with read-after-write verification."""
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="Kill switch is active; Slack sending paused")

    payload: dict[str, object] = {
        "channel": body.channel.strip(),
        "text": body.text.strip(),
        "as_bot": body.as_bot,
    }
    if body.thread_ts:
        payload["thread_ts"] = body.thread_ts
    if body.slack_user_id:
        payload["slack_user_id"] = body.slack_user_id

    ts_key = int(datetime.now(timezone.utc).timestamp() * 1000)
    action, verdict = engine.propose(
        C.ACTION_POST_MESSAGE,
        payload,
        idempotency_key=f"slack-send:{user.id}:{body.channel.strip()}:{ts_key}",
        note=f"Explicit Slack message ({'bot' if body.as_bot else 'user'})",
    )
    if not verdict.allowed or action.state in (C.ACTION_FAILED, C.ACTION_REJECTED):
        db.commit()
        detail = "; ".join(verdict.reasons) if verdict.reasons else (action.error or "Action forbidden by policy")
        raise HTTPException(status_code=403, detail=detail)

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = db.scalar(select(Approval).where(Approval.action_id == action.id))
        if approval is None:
            raise HTTPException(status_code=500, detail="Missing approval record for Slack send")
        try:
            action = engine.decide(
                approval.id,
                approved=True,
                decided_by="user",
                note="Direct Slack message from Communications",
            )
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    action = engine.execute(action)
    if action.state != C.ACTION_SUCCEEDED:
        db.commit()
        raise HTTPException(status_code=400, detail=action.error or "Slack send failed")

    verified_payload = ((action.verification or {}).get("observed") or {}).get("payload") or {}
    ext_id = str((action.result or {}).get("external_id") or "")
    posted_channel = str(
        verified_payload.get("channel")
        or (ext_id.split(":", 1)[0] if ":" in ext_id else "")
        or body.channel.strip()
    )
    sent_as = str((action.result or {}).get("sent_as") or ("bot" if body.as_bot else "user"))
    now = datetime.now(timezone.utc)

    if body.conversation_id:
        conv = db.get(Conversation, body.conversation_id)
        if conv and conv.user_id == user.id:
            msg_ext = str((action.result or {}).get("external_id") or f"slack:{posted_channel}:{action.id}")
            if not db.scalar(
                select(Message).where(
                    Message.user_id == user.id,
                    Message.source == "slack",
                    Message.external_id == msg_ext,
                )
            ):
                db.add(
                    Message(
                        user_id=user.id,
                        conversation_id=conv.id,
                        source="slack",
                        external_id=msg_ext,
                        from_person_id=None,
                        direction="outbound",
                        subject=conv.subject,
                        body=body.text.strip(),
                        sent_at=now,
                        intent="fyi",
                        urgency="normal",
                        requires_response=False,
                        confidence=1.0,
                        entities={"channel": posted_channel, "sent_as": sent_as},
                    )
                )
            conv.state = "waiting"
            conv.last_activity_at = now

    audit.record(
        db,
        user.id,
        C.AUDIT_EXECUTE,
        f"Sent Slack message as {sent_as} to {posted_channel}",
        detail={"channel": posted_channel, "sent_as": sent_as, "action_id": action.id},
        action_id=action.id,
    )
    db.commit()
    return {
        "ok": True,
        "channel": posted_channel,
        "sent_as": sent_as,
        "action": action_out(action),
    }


@router.get("/integrations/github/status")
def github_status(
    verify: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows = _sync_google_integration_mode(db, user)
    row = next((r for r in rows if r.provider == "github"), None)
    token_present = has_github_credentials(db, user.id)
    token_valid: bool | None = None
    verify_error: str | None = None
    account_info: dict[str, object] | None = None
    if verify and token_present:
        try:
            account_info = verify_github_connection(user_id=user.id)
            token_valid = True
            if row:
                if account_info.get("login"):
                    row.account_email = f"@{account_info['login']}"
                row.status = C.INTEGRATION_CONNECTED
                row.mode = "live"
                row.health_note = None
                row.last_sync_at = datetime.now(timezone.utc)
                db.commit()
        except ProviderError as exc:
            token_valid = False
            verify_error = str(exc)
    return {
        "integration_mode": settings.integration_mode,
        "token_configured": token_present,
        "watched_repos": settings.github_repos,
        "token_valid": token_valid,
        "verify_error": verify_error,
        "account": account_info,
        "integration": integration_out(row) if row else None,
    }


@router.post("/integrations/github/sync")
def sync_github(
    max_results: int = 20,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="Kill switch is active; GitHub sync paused")
    if settings.integration_mode != "live":
        raise HTTPException(status_code=400, detail="GitHub sync requires INTEGRATION_MODE=live")
    try:
        return sync_github_activity(
            db,
            user,
            max_results=max(1, min(max_results, 50)),
            process=True,
        )
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/integrations/github/pulls/decide")
def decide_github_pr(
    body: GitHubPRDecisionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    engine: ExecutionEngine = Depends(execution_engine),
):
    """Accept/merge, approve, or reject/close a GitHub Pull Request with verified read-back."""
    if kill_switch_active(user, db):
        raise HTTPException(status_code=409, detail="Kill switch is active; GitHub PR actions paused")

    repo = body.repo.strip()
    kind = C.ACTION_REJECT_PR if body.decision == "reject" else C.ACTION_APPROVE_PR
    payload: dict[str, object] = {
        "repo": repo,
        "issue_number": body.issue_number,
        "body": body.comment.strip(),
    }
    if kind == C.ACTION_APPROVE_PR:
        payload["merge"] = body.decision == "accept"
        payload["merge_method"] = body.merge_method
    else:
        payload["close"] = True

    ts_key = int(datetime.now(timezone.utc).timestamp() * 1000)
    action, verdict = engine.propose(
        kind,
        payload,
        idempotency_key=f"gh-pr:{user.id}:{repo}:{body.issue_number}:{body.decision}:{ts_key}",
        note=f"Explicit PR {body.decision} decision",
    )
    if not verdict.allowed or action.state in (C.ACTION_FAILED, C.ACTION_REJECTED):
        db.commit()
        detail = "; ".join(verdict.reasons) if verdict.reasons else (action.error or "Action forbidden by policy")
        raise HTTPException(status_code=403, detail=detail)

    if action.state == C.ACTION_AWAITING_APPROVAL:
        approval = db.scalar(select(Approval).where(Approval.action_id == action.id))
        if approval is None:
            raise HTTPException(status_code=500, detail="Missing approval record for PR action")
        try:
            action = engine.decide(
                approval.id,
                approved=True,
                decided_by="user",
                note=f"Direct PR {body.decision} from Communications",
            )
        except ExecutionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    action = engine.execute(action)
    if action.state != C.ACTION_SUCCEEDED:
        db.commit()
        raise HTTPException(status_code=400, detail=action.error or "GitHub PR action failed")

    pr_update = reconcile_pr_decision_state(
        db,
        user,
        action=action,
        conversation_id=body.conversation_id,
    )
    db.commit()
    return {
        "ok": True,
        "decision": body.decision,
        "pr": pr_update,
        "action": action_out(action),
    }


@router.post("/webhooks/slack")
async def slack_webhook(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    raw_body = await request.body()
    if not verify_slack_webhook_signature(
        body_bytes=raw_body,
        timestamp=request.headers.get("X-Slack-Request-Timestamp"),
        signature=request.headers.get("X-Slack-Signature"),
    ):
        raise HTTPException(status_code=401, detail="Invalid Slack webhook signature")
    payload = await request.json()
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge")}
    if kill_switch_active(user, db):
        return {"ok": True, "ignored": "kill_switch_active"}

    event_data = payload.get("event") or {}
    if event_data.get("type") not in ("message", "app_mention"):
        return {"ok": True, "ignored": event_data.get("type")}

    from app.integrations.slack_live import _load_slack_tokens
    from app.orchestrator import Orchestrator

    bot_token = ""
    try:
        bot_token, _ = _load_slack_tokens(user.id)
    except ProviderError:
        bot_token = ""
    ev, created = ingest_slack_event_payload(
        db,
        user,
        event_data,
        bot_token=bot_token,
    )
    db.commit()
    processed = 0
    if created and ev:
        processed = len(Orchestrator(db, user).process_pending(limit=5))
    return {"ok": True, "created": created, "processed": processed}


@router.post("/webhooks/github")
async def github_webhook(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    raw_body = await request.body()
    if not verify_github_webhook_signature(
        body_bytes=raw_body,
        signature=request.headers.get("X-Hub-Signature-256"),
    ):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")
    if kill_switch_active(user, db):
        return {"ok": True, "ignored": "kill_switch_active"}
    event_name = str(request.headers.get("X-GitHub-Event") or "ping")
    payload = await request.json()
    if event_name == "ping":
        return {"ok": True, "pong": True}

    from app.orchestrator import Orchestrator

    ev, created = ingest_github_webhook_payload(db, user, event_name, payload)
    db.commit()
    processed = 0
    if created and ev:
        processed = len(Orchestrator(db, user).process_pending(limit=5))
    return {"ok": True, "created": created, "processed": processed}


@router.post("/integrations/{provider}/reconnect")
def reconnect(provider: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if provider not in PROVIDER_CAPABILITIES:
        raise HTTPException(status_code=404, detail="unknown provider")
    integration = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id, Integration.provider == provider
        )
    )
    if integration is None:
        integration = Integration(
            user_id=user.id,
            provider=provider,
            status=C.INTEGRATION_CONNECTED,
            mode=settings.integration_mode if provider in ("gmail", "google_calendar", "slack", "github") else "mock",
            account_email=user.email,
            scopes=[],
        )
        db.add(integration)

    if settings.integration_mode == "live" and provider in ("gmail", "google_calendar"):
        raw = (
            decrypt_token(integration.encrypted_refresh_token)
            if integration.encrypted_refresh_token
            else None
        )
        if not raw:
            raise HTTPException(
                status_code=400,
                detail="Google OAuth token missing. Use Connect Google to authorize.",
            )
        try:
            refresh_access_token(raw, force=True)
        except ProviderError as exc:
            integration.status = C.INTEGRATION_DISCONNECTED
            integration.health_note = str(exc)
            db.commit()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif settings.integration_mode == "live" and provider == "slack":
        try:
            info = verify_slack_connection(user_id=user.id)
            integration.mode = "live"
            team_label = str(info.get("url") or info.get("team") or "").replace("https://", "").rstrip("/")
            if team_label:
                integration.account_email = team_label
            integration.scopes = list(SLACK_BOT_SCOPES)
        except ProviderError as exc:
            integration.status = C.INTEGRATION_DISCONNECTED
            integration.health_note = str(exc)
            db.commit()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif settings.integration_mode == "live" and provider == "github":
        try:
            info = verify_github_connection(user_id=user.id)
            integration.mode = "live"
            if info.get("login"):
                integration.account_email = f"@{info['login']}"
            integration.scopes = list(GITHUB_SCOPES)
        except ProviderError as exc:
            integration.status = C.INTEGRATION_DISCONNECTED
            integration.health_note = str(exc)
            db.commit()
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    integration.status = C.INTEGRATION_CONNECTED
    integration.health_note = "Socket Mode enabled" if (provider == "slack" and settings.slack_app_token.strip() and settings.integration_mode == "live") else None
    integration.last_sync_at = datetime.now(timezone.utc)
    audit.record(
        db,
        user.id,
        C.AUDIT_OBSERVE,
        f"Reconnected {provider}",
        detail={"provider": provider},
        actor="user",
    )
    db.commit()
    return integration_out(integration)


@router.post("/integrations/faults")
def inject_fault(body: FaultInjection):
    """Inject a deterministic provider fault.

    `timeout_after_commit` is the important one: the provider applies the change
    and then loses the response, which is exactly the case a naive retry turns
    into a duplicate.
    """
    MockProviderState.inject_fault(
        body.provider, body.operation, body.mode, times=body.times
    )
    return {"injected": body.model_dump()}


@router.delete("/integrations/faults")
def clear_faults():
    MockProviderState.clear_all()
    return {"cleared": True}
