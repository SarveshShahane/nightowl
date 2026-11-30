"""Tests for live Slack and GitHub integrations, adapters, webhooks, and verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import constants as C
from app.core.config.settings import settings
from app.core.security.crypto import encrypt_token
from app.db.models import Approval, Event, Integration
from app.db.session import get_db
from app.integrations.github_live import set_http_client_factory as set_github_http_factory
from app.integrations.google_live import set_http_client_factory as set_google_http_factory
from app.integrations.slack_live import (
    process_slack_socket_frame,
    set_http_client_factory as set_slack_http_factory,
)
from app.main import app


def _client(db):
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_slack_live_sync_reply_workflow_and_verify(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-test-token")
    monkeypatch.setattr(settings, "slack_app_token", "xapp-test-token")

    posted_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        if path == "auth.test":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "team": "Northwind HQ",
                    "team_id": "T01TEST",
                    "user": "nightowl",
                    "user_id": "U99BOT",
                    "url": "https://northwind-live.slack.com/",
                },
            )
        if path == "conversations.list":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "channels": [
                        {"id": "C01ENG", "name": "eng-api", "is_member": True},
                    ],
                },
            )
        if path == "conversations.history":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {
                            "type": "message",
                            "user": "U01PRIYA",
                            "text": "<@U99BOT> Can you confirm the API integration status before release?",
                            "ts": "1764450000.000100",
                        },
                        {
                            "type": "message",
                            "subtype": "channel_join",
                            "user": "U99BOT",
                            "text": "joined the channel",
                            "ts": "1764449900.000050",
                        },
                    ],
                },
            )
        if path == "users.info":
            uid = request.url.params.get("user")
            if uid == "U99BOT":
                return httpx.Response(
                    200,
                    json={"ok": True, "user": {"id": "U99BOT", "name": "nightowl", "profile": {"real_name": "NightOwl"}}},
                )
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "user": {
                        "id": "U01PRIYA",
                        "name": "priya",
                        "profile": {"real_name": "Priya Raman", "email": "priya@northwind.dev"},
                    },
                },
            )
        if path == "chat.postMessage":
            body = json.loads(request.content.decode("utf-8"))
            posted_messages.append(body)
            return httpx.Response(
                200,
                json={"ok": True, "channel": body["channel"], "ts": "1764450123.000200"},
            )
        if path == "conversations.replies":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {
                            "ts": "1764450123.000200",
                            "thread_ts": posted_messages[-1].get("thread_ts"),
                            "text": posted_messages[-1]["text"],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        # 1. Status endpoint updates seeded Slack row cleanly into live mode.
        status_resp = client.get("/api/integrations/slack/status?verify=true")
        assert status_resp.status_code == 200
        sdata = status_resp.json()
        assert sdata["token_valid"] is True
        assert sdata["socket_mode_configured"] is True
        assert sdata["integration"]["mode"] == "live"
        assert sdata["integration"]["account"] == "northwind-live.slack.com"

        # 2. Sync ingests Slack question and triggers INBOX_REPLY -> pending Slack post_message approval.
        sync_resp = client.post("/api/integrations/slack/sync")
        assert sync_resp.status_code == 200
        sync_body = sync_resp.json()
        assert sync_body["channels_checked"] == 1
        assert sync_body["new_events"] == 1
        assert sync_body["processed"] == 1

        pending = client.get("/api/approvals").json()["pending"]
        slack_approval = next(
            a for a in pending if a.get("action") and a["action"]["kind"] == C.ACTION_POST_MESSAGE
        )
        assert slack_approval["action"]["payload"]["channel"] == "C01ENG"

        # 3. Edit Slack draft before approving & verify chat.postMessage sends edited text to thread.
        edited_reply = "API integration v2 is green in staging and ready for sign-off."
        decide_resp = client.post(
            f"/api/approvals/{slack_approval['id']}/decide",
            json={
                "approved": True,
                "note": "Verified staging status before replying in Slack",
                "edited_payload": {"text": edited_reply},
            },
        )
        assert decide_resp.status_code == 200
        result = decide_resp.json()
        assert result["action"]["state"] == C.ACTION_SUCCEEDED
        assert result["action"]["verification"]["verified"] is True
        assert len(posted_messages) == 1
        assert posted_messages[0]["channel"] == "C01ENG"
        assert posted_messages[0]["thread_ts"] == "1764450000.000100"
        assert posted_messages[0]["text"] == edited_reply
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_socket_frame_and_webhook_signature(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-socket-test")
    monkeypatch.setattr(settings, "slack_signing_secret", "slack-signing-secret")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        if path == "users.info":
            return httpx.Response(
                200,
                json={"ok": True, "user": {"id": "U02MARCUS", "name": "marcus", "profile": {"real_name": "Marcus Webb"}}},
            )
        return httpx.Response(200, json={"ok": True})

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        # 1. Socket Mode live frame ingestion
        count = process_slack_socket_frame(
            {
                "type": "events_api",
                "envelope_id": "env-123",
                "payload": {
                    "authorizations": [{"user_id": "U99BOT"}],
                    "event": {
                        "type": "app_mention",
                        "user": "U02MARCUS",
                        "channel": "C02OPS",
                        "text": "FYI the release dashboard was updated.",
                        "ts": "1764451000.000100",
                    },
                },
            }
        )
        assert count == 1
        ev = db.scalar(
            select(Event).where(Event.source == "slack", Event.external_id == "C02OPS:1764451000.000100")
        )
        assert ev is not None

        # 2. Signed Slack URL verification webhook + signature enforcement
        challenge_bytes = json.dumps({"type": "url_verification", "challenge": "abc-xyz"}).encode("utf-8")
        bad_resp = client.post(
            "/api/webhooks/slack",
            content=challenge_bytes,
            headers={"Content-Type": "application/json", "X-Slack-Request-Timestamp": str(int(time.time())), "X-Slack-Signature": "v0=bad"},
        )
        assert bad_resp.status_code == 401

        ts_str = str(int(time.time()))
        sig = hmac.new(
            b"slack-signing-secret",
            b"v0:" + ts_str.encode("utf-8") + b":" + challenge_bytes,
            hashlib.sha256,
        ).hexdigest()
        ok_resp = client.post(
            "/api/webhooks/slack",
            content=challenge_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Slack-Request-Timestamp": ts_str,
                "X-Slack-Signature": f"v0={sig}",
            },
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {"challenge": "abc-xyz"}
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_github_live_sync_comment_approval_and_webhook(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "github_token", "github_pat_test")
    monkeypatch.setattr(settings, "github_repos", ["northwind/api"])
    monkeypatch.setattr(settings, "github_webhook_secret", "gh-hook-secret")

    posted_comments: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/user":
            return httpx.Response(200, json={"login": "avery-gh", "name": "Avery Chen"})
        if path == "/notifications":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "notif-42",
                        "reason": "mention",
                        "updated_at": "2026-11-30T00:10:00Z",
                        "repository": {"full_name": "northwind/api"},
                        "subject": {
                            "type": "PullRequest",
                            "title": "Add OAuth retry guard",
                            "url": "https://api.github.com/repos/northwind/api/pulls/42",
                            "latest_comment_url": "https://api.github.com/repos/northwind/api/issues/comments/7001",
                        },
                    }
                ],
            )
        if path == "/repos/northwind/api/issues/comments/7001":
            return httpx.Response(
                200,
                json={
                    "id": 7001,
                    "user": {"login": "priyaraman", "name": "Priya Raman"},
                    "body": "Can you confirm if OAuth retry tests pass before merge?",
                },
            )
        if path == "/repos/northwind/api/issues/comments" and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 7002,
                        "user": {"login": "avery-gh"},
                        "issue_url": "https://api.github.com/repos/northwind/api/issues/42",
                        "body": "Working on it",
                        "updated_at": "2026-11-30T00:05:00Z",
                    }
                ],
            )
        if path == "/repos/northwind/api/issues/42/comments" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            posted_comments.append(body)
            return httpx.Response(
                201,
                json={
                    "id": 9001,
                    "body": body["body"],
                    "html_url": "https://github.com/northwind/api/pull/42#issuecomment-9001",
                },
            )
        if path == "/repos/northwind/api/issues/comments/9001":
            return httpx.Response(
                200,
                json={"id": 9001, "body": posted_comments[-1]["body"]},
            )
        return httpx.Response(404)

    set_github_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        # 1. Verify status upgrades seeded degraded GitHub integration cleanly.
        status_resp = client.get("/api/integrations/github/status?verify=true")
        assert status_resp.status_code == 200
        sdata = status_resp.json()
        assert sdata["token_valid"] is True
        assert sdata["integration"]["status"] == C.INTEGRATION_CONNECTED
        assert sdata["integration"]["account"] == "@avery-gh"

        # 2. Sync pulls collaborator notification (skipping self comment 7002) and opens approval.
        sync_resp = client.post("/api/integrations/github/sync")
        assert sync_resp.status_code == 200
        sync_body = sync_resp.json()
        assert sync_body["new_events"] == 1
        assert sync_body["processed"] == 1

        pending = client.get("/api/approvals").json()["pending"]
        gh_approval = next(
            a for a in pending if a.get("action") and a["action"]["kind"] == C.ACTION_CREATE_COMMENT
        )
        assert gh_approval["action"]["payload"]["repo"] == "northwind/api"
        assert gh_approval["action"]["payload"]["issue_number"] == 42

        edited_comment = "Confirmed — all 73 backend tests pass, ready to merge."
        decide_resp = client.post(
            f"/api/approvals/{gh_approval['id']}/decide",
            json={"approved": True, "edited_payload": {"body": edited_comment}},
        )
        assert decide_resp.status_code == 200
        ddata = decide_resp.json()
        assert ddata["action"]["state"] == C.ACTION_SUCCEEDED
        assert ddata["action"]["verification"]["verified"] is True
        assert posted_comments == [{"body": edited_comment}]

        # 3. GitHub webhook signature verification & PR review ingestion.
        hook_payload = json.dumps(
            {
                "action": "created",
                "repository": {"full_name": "northwind/api"},
                "issue": {"number": 55, "title": "Webhook support"},
                "comment": {
                    "id": 8888,
                    "user": {"login": "mwebb"},
                    "body": "FYI webhook docs look good.",
                    "created_at": "2026-11-30T00:20:00Z",
                },
            }
        ).encode("utf-8")
        bad_hook = client.post(
            "/api/webhooks/github",
            content=hook_payload,
            headers={"Content-Type": "application/json", "X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": "sha256=wrong"},
        )
        assert bad_hook.status_code == 401

        sig = "sha256=" + hmac.new(b"gh-hook-secret", hook_payload, hashlib.sha256).hexdigest()
        ok_hook = client.post(
            "/api/webhooks/github",
            content=hook_payload,
            headers={"Content-Type": "application/json", "X-GitHub-Event": "issue_comment", "X-Hub-Signature-256": sig},
        )
        assert ok_hook.status_code == 200
        assert ok_hook.json()["created"] is True
    finally:
        set_github_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_partial_scopes_graceful_fallback(db, user, monkeypatch):
    """When Slack bot only has channels:history + chat:write (no channels:read), sync falls back cleanly."""
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-partial-scope")
    monkeypatch.setattr(settings, "slack_sync_channels", [])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        if path == "auth.test":
            return httpx.Response(
                200,
                json={"ok": True, "team": "Nightowl", "user": "nightowl", "user_id": "U0BOT", "url": "https://nightowl.slack.com/"},
            )
        if path == "conversations.list":
            return httpx.Response(200, json={"ok": False, "error": "missing_scope", "needed": "channels:read"})
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        resp = client.post("/api/integrations/slack/sync")
        assert resp.status_code == 200
        body = resp.json()
        assert body["channels_checked"] == 0
        assert "channels:read" in body["warning"]
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_user_token_syncs_and_replies_to_personal_dms(db, user, monkeypatch):
    """Optional SLACK_USER_TOKEN unlocks personal 1:1 Slack DMs alongside a minimal bot token."""
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-minimal")
    monkeypatch.setattr(settings, "slack_user_token", "xoxp-user-dm")

    posted_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        auth = request.headers.get("Authorization", "")
        is_user_tok = auth == "Bearer xoxp-user-dm"
        if path == "auth.test":
            if is_user_tok:
                return httpx.Response(200, json={"ok": True, "user_id": "U0ME", "team": "Nightowl", "url": "https://nightowl.slack.com/"})
            return httpx.Response(200, json={"ok": True, "user_id": "U0BOT", "team": "Nightowl", "url": "https://nightowl.slack.com/"})
        if path == "conversations.list":
            if not is_user_tok:
                return httpx.Response(200, json={"ok": False, "error": "missing_scope", "needed": "channels:read"})
            return httpx.Response(
                200,
                json={"ok": True, "channels": [{"id": "D01HUMAN", "is_im": True, "user": "U01PRIYA"}]},
            )
        if path == "conversations.history":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"type": "message", "user": "U0ME", "text": "Sent you the deck", "ts": "1764452000.000100"},
                        {"type": "message", "user": "U01PRIYA", "text": "Can you confirm if the API migration is still on track?", "ts": "1764452001.000200"},
                    ],
                },
            )
        if path == "users.info":
            return httpx.Response(
                200,
                json={"ok": True, "user": {"id": "U01PRIYA", "name": "priya", "profile": {"real_name": "Priya Raman", "email": "priya@northwind.dev"}}},
            )
        if path == "chat.postMessage":
            posted_auth.append(auth)
            body = json.loads(request.content.decode("utf-8"))
            if not is_user_tok:
                return httpx.Response(200, json={"ok": False, "error": "channel_not_found"})
            return httpx.Response(200, json={"ok": True, "channel": body["channel"], "ts": "1764452010.000300"})
        if path == "conversations.replies":
            return httpx.Response(
                200,
                json={"ok": True, "messages": [{"ts": "1764452010.000300", "text": "Confirmed, migration is on track."}]},
            )
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        sync_resp = client.post("/api/integrations/slack/sync")
        assert sync_resp.status_code == 200
        body = sync_resp.json()
        assert body["channels_checked"] == 1
        assert body["new_events"] == 1
        assert "warning" not in body

        convs = client.get("/api/conversations").json()["conversations"]
        dm_conv = next(c for c in convs if c["subject"].startswith("DM ·"))
        assert "Priya Raman" in dm_conv["subject"]

        pending = client.get("/api/approvals").json()["pending"]
        dm_approval = next(a for a in pending if a.get("action") and a["action"]["kind"] == C.ACTION_POST_MESSAGE)
        decide = client.post(
            f"/api/approvals/{dm_approval['id']}/decide",
            json={"approved": True, "edited_payload": {"text": "Confirmed, migration is on track."}},
        )
        assert decide.status_code == 200
        assert decide.json()["action"]["state"] == C.ACTION_SUCCEEDED
        assert "Bearer xoxp-user-dm" in posted_auth
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_rejects_app_token_in_bot_token_slot_clearly(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xapp-1-wrong-slot")

    client = _client(db)
    try:
        resp = client.post("/api/integrations/slack/sync")
        assert resp.status_code == 400
        assert "xoxb-" in resp.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_slack_channel_not_found_returns_helpful_warning(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-minimal")
    monkeypatch.setattr(settings, "slack_sync_channels", ["https://nightowl.slack.com/archives/C09BADCHAN"])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        if path == "auth.test":
            return httpx.Response(200, json={"ok": True, "team": "Nightowl", "user_id": "U0BOT", "url": "https://nightowl.slack.com/"})
        if path == "conversations.list":
            return httpx.Response(200, json={"ok": False, "error": "missing_scope", "needed": "channels:read"})
        if path == "conversations.history":
            return httpx.Response(200, json={"ok": False, "error": "channel_not_found"})
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        resp = client.post("/api/integrations/slack/sync")
        assert resp.status_code == 200
        body = resp.json()
        assert body["channels_checked"] == 0
        assert "C09BADCHAN (channel_not_found)" in body["warning"]
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_github_sync_ingests_authored_and_open_prs_without_self_reply(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "github_token", "github_pat_prs")
    monkeypatch.setattr(settings, "github_repos", [])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/user":
            return httpx.Response(200, json={"login": "SarveshShahane", "name": "Sarvesh"})
        if path == "/notifications":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "notif-pr-open",
                        "reason": "author",
                        "updated_at": "2026-11-30T09:00:00Z",
                        "repository": {"full_name": "sa7vic/Orion"},
                        "subject": {
                            "type": "PullRequest",
                            "title": "Enhance backend configuration",
                            "url": "https://api.github.com/repos/sa7vic/Orion/pulls/12",
                            "latest_comment_url": None,
                        },
                    },
                    {
                        "id": "notif-pr-closed",
                        "reason": "author",
                        "updated_at": "2026-11-29T09:00:00Z",
                        "repository": {"full_name": "isoe2025/webiste"},
                        "subject": {
                            "type": "PullRequest",
                            "title": "Old completed PR",
                            "url": "https://api.github.com/repos/isoe2025/webiste/pulls/3",
                            "latest_comment_url": None,
                        },
                    },
                ],
            )
        if path == "/repos/sa7vic/Orion/pulls/12":
            return httpx.Response(
                200,
                json={
                    "id": 1200,
                    "number": 12,
                    "state": "open",
                    "user": {"login": "SarveshShahane", "name": "Sarvesh"},
                    "body": "Let us schedule a sync tomorrow at 10am to check config.",
                    "html_url": "https://github.com/sa7vic/Orion/pull/12",
                },
            )
        if path == "/repos/isoe2025/webiste/pulls/3":
            return httpx.Response(
                200,
                json={
                    "id": 300,
                    "number": 3,
                    "state": "closed",
                    "user": {"login": "SarveshShahane", "name": "Sarvesh"},
                    "body": "Let us meet tomorrow at 11am",
                },
            )
        if path == "/search/issues":
            q = request.url.params.get("q", "").lower()
            assert "is:open" in q
            if "user:sarveshshahane" in q:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "number": 1,
                                "state": "open",
                                "repository_url": "https://api.github.com/repos/SarveshShahane/CP_Challenge_2026",
                                "title": "Add README for CP Challenge 2026",
                                "body": "Please meet or review whenever free tomorrow at 3pm?",
                                "user": {"login": "Rahul3106", "name": "Rahul"},
                                "updated_at": "2026-11-30T10:00:00Z",
                                "html_url": "https://github.com/SarveshShahane/CP_Challenge_2026/pull/1",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"items": []})
        if path == "/user/repos":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    set_github_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        before_action_ids = {a["id"] for a in client.get("/api/actions").json()["actions"]}
        resp = client.post("/api/integrations/github/sync")
        assert resp.status_code == 200
        body = resp.json()
        assert body["new_events"] == 2
        assert body["processed"] == 2

        convs = client.get("/api/conversations").json()["conversations"]
        gh_subjects = [c["subject"] for c in convs if "github" in (c.get("sources") or [])]
        assert any("Enhance backend configuration" in s for s in gh_subjects)
        assert any("SarveshShahane/CP_Challenge_2026#1" in s for s in gh_subjects)
        assert not any("Old completed PR" in s for s in gh_subjects)

        # GitHub PRs must NEVER trigger new calendar events, emails, or self-reply comments.
        new_actions = [
            a
            for a in client.get("/api/actions").json()["actions"]
            if a["id"] not in before_action_ids
        ]
        assert not any(a["kind"] in (C.ACTION_CREATE_EVENT, C.ACTION_SEND_EMAIL) for a in new_actions)
        pending = client.get("/api/approvals").json()["pending"]
        assert not any(
            a.get("action")
            and a["action"]["kind"] == C.ACTION_CREATE_COMMENT
            and a["action"]["payload"].get("repo") == "sa7vic/Orion"
            for a in pending
        )
    finally:
        set_github_http_factory(None)
        app.dependency_overrides.clear()


def test_github_pr_accept_and_merge_live(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "github_token", "ghp_live_token")

    api_calls: list[tuple[str, str, dict | None]] = []
    pr_merged = False
    reviews_posted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pr_merged
        path = request.url.path
        payload = json.loads(request.content.decode("utf-8")) if request.content else None
        api_calls.append((request.method, path, payload))

        if path == "/user":
            return httpx.Response(200, json={"login": "SarveshShahane", "name": "Sarvesh"})
        if path == "/notifications":
            return httpx.Response(200, json=[])
        if path == "/search/issues":
            q = request.url.params.get("q", "").lower()
            if "user:sarveshshahane" in q:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": 9901,
                                "number": 1,
                                "state": "open",
                                "title": "Add README for CP Challenge 2026",
                                "body": "Adds getting started README.",
                                "user": {"login": "Rahul3106", "name": "Rahul"},
                                "updated_at": "2026-11-30T10:00:00Z",
                                "html_url": "https://github.com/SarveshShahane/CP_Challenge_2026/pull/1",
                                "repository_url": "https://api.github.com/repos/SarveshShahane/CP_Challenge_2026",
                                "pull_request": {"html_url": "https://github.com/SarveshShahane/CP_Challenge_2026/pull/1"},
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"items": []})
        if path == "/user/repos":
            return httpx.Response(200, json=[])
        if path == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "number": 1,
                    "state": "closed" if pr_merged else "open",
                    "merged": pr_merged,
                    "html_url": "https://github.com/SarveshShahane/CP_Challenge_2026/pull/1",
                },
            )
        if path == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1/reviews" and request.method == "POST":
            reviews_posted.append({"id": 501, "state": "APPROVED", "body": (payload or {}).get("body")})
            return httpx.Response(200, json=reviews_posted[-1])
        if path == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1/reviews" and request.method == "GET":
            return httpx.Response(200, json=reviews_posted)
        if path == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1/merge" and request.method == "PUT":
            pr_merged = True
            return httpx.Response(200, json={"merged": True, "sha": "abc123merge"})
        return httpx.Response(404)

    set_github_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        sync_resp = client.post("/api/integrations/github/sync")
        assert sync_resp.status_code == 200

        convs = client.get("/api/conversations").json()["conversations"]
        pr_conv = next(
            c for c in convs if c.get("github_pr") and c["github_pr"]["repo"] == "SarveshShahane/CP_Challenge_2026"
        )
        assert pr_conv["github_pr"]["number"] == 1
        assert pr_conv["github_pr"]["state"] == "open"

        decide_resp = client.post(
            "/api/integrations/github/pulls/decide",
            json={
                "repo": "SarveshShahane/CP_Challenge_2026",
                "issue_number": 1,
                "decision": "accept",
                "comment": "Looks clean, shipping!",
                "merge_method": "squash",
                "conversation_id": pr_conv["id"],
            },
        )
        assert decide_resp.status_code == 200, decide_resp.text
        data = decide_resp.json()
        assert data["ok"] is True
        assert data["pr"]["state"] == "merged"
        assert data["action"]["state"] == C.ACTION_SUCCEEDED
        assert data["action"]["verification"]["verified"] is True

        assert any(
            m == "POST"
            and p == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1/reviews"
            and (pl or {}).get("event") == "APPROVE"
            for m, p, pl in api_calls
        )
        assert any(
            m == "PUT"
            and p == "/repos/SarveshShahane/CP_Challenge_2026/pulls/1/merge"
            and (pl or {}).get("merge_method") == "squash"
            for m, p, pl in api_calls
        )

        updated_convs = client.get("/api/conversations").json()["conversations"]
        updated_conv = next(c for c in updated_convs if c["id"] == pr_conv["id"])
        assert updated_conv["state"] == "resolved"
        assert updated_conv["github_pr"]["state"] == "merged"

        tasks = client.get("/api/tasks").json()["tasks"]
        pr_tasks = [t for t in tasks if "CP_Challenge_2026#1" in t["title"]]
        assert all(t["status"] == C.TASK_DONE for t in pr_tasks)

        memories = client.get("/api/memory").json()["memories"]
        assert any(
            m["subject"] == "SarveshShahane/CP_Challenge_2026#1" and "accepted & merged" in m["content"]
            for m in memories
        )
    finally:
        set_github_http_factory(None)
        app.dependency_overrides.clear()


def test_github_pr_approve_only_and_reject_close_live(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "github_token", "ghp_live_token")

    state = {"closed": False, "reviews": []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        payload = json.loads(request.content.decode("utf-8")) if request.content else None

        if path == "/user":
            return httpx.Response(200, json={"login": "reviewer", "name": "Reviewer"})
        if path == "/notifications":
            return httpx.Response(200, json=[])
        if path == "/search/issues":
            q = request.url.params.get("q", "")
            if "involves:reviewer" in q:
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": 7711,
                                "number": 7,
                                "state": "open",
                                "title": "Refactor retry loop",
                                "body": "Changes retry defaults.",
                                "user": {"login": "contributor", "name": "Contributor"},
                                "updated_at": "2026-11-30T11:00:00Z",
                                "html_url": "https://github.com/acme/api/pull/7",
                                "repository_url": "https://api.github.com/repos/acme/api",
                                "pull_request": {"html_url": "https://github.com/acme/api/pull/7"},
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"items": []})
        if path == "/user/repos":
            return httpx.Response(200, json=[])
        if path == "/repos/acme/api/pulls/7" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "number": 7,
                    "state": "closed" if state["closed"] else "open",
                    "merged": False,
                    "html_url": "https://github.com/acme/api/pull/7",
                },
            )
        if path == "/repos/acme/api/pulls/7" and request.method == "PATCH":
            if (payload or {}).get("state") == "closed":
                state["closed"] = True
            return httpx.Response(
                200,
                json={"number": 7, "state": "closed", "html_url": "https://github.com/acme/api/pull/7"},
            )
        if path == "/repos/acme/api/pulls/7/reviews" and request.method == "POST":
            ev = (payload or {}).get("event")
            rstate = "APPROVED" if ev == "APPROVE" else "CHANGES_REQUESTED"
            state["reviews"].append({"id": 700 + len(state["reviews"]), "state": rstate})
            return httpx.Response(200, json=state["reviews"][-1])
        if path == "/repos/acme/api/pulls/7/reviews" and request.method == "GET":
            return httpx.Response(200, json=state["reviews"])
        return httpx.Response(404)

    set_github_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        assert client.post("/api/integrations/github/sync").status_code == 200
        pr_conv = next(
            c
            for c in client.get("/api/conversations").json()["conversations"]
            if c.get("github_pr") and c["github_pr"]["repo"] == "acme/api"
        )

        approve_resp = client.post(
            "/api/integrations/github/pulls/decide",
            json={
                "repo": "acme/api",
                "issue_number": 7,
                "decision": "approve_only",
                "comment": "Code looks good pending CI",
                "conversation_id": pr_conv["id"],
            },
        )
        assert approve_resp.status_code == 200, approve_resp.text
        assert approve_resp.json()["pr"]["state"] == "approved"
        assert state["closed"] is False

        reject_resp = client.post(
            "/api/integrations/github/pulls/decide",
            json={
                "repo": "acme/api",
                "issue_number": 7,
                "decision": "reject",
                "comment": "Missing regression test; closing.",
                "conversation_id": pr_conv["id"],
            },
        )
        assert reject_resp.status_code == 200, reject_resp.text
        assert reject_resp.json()["pr"]["state"] == "closed"
        assert state["closed"] is True

        refreshed = next(
            c for c in client.get("/api/conversations").json()["conversations"] if c["id"] == pr_conv["id"]
        )
        assert refreshed["state"] == "resolved"
        assert refreshed["github_pr"]["state"] == "closed"
    finally:
        set_github_http_factory(None)
        app.dependency_overrides.clear()


def test_pr_action_policy_gating_and_approval_edit(db, user, monkeypatch):
    monkeypatch.setattr(settings, "integration_mode", "mock")
    from app.execution.engine import ExecutionEngine

    client = _client(db)
    try:
        engine = ExecutionEngine(db, user)
        action, verdict = engine.propose(
            C.ACTION_APPROVE_PR,
            {"repo": "acme/api", "issue_number": 12, "body": "Initial draft", "merge": True},
            idempotency_key="pr-policy-test-1",
            note="AI-proposed PR merge",
        )
        db.commit()

        assert verdict.risk == C.RISK_HIGH
        assert verdict.autonomy == C.AUTONOMY_APPROVAL
        assert action.state == C.ACTION_AWAITING_APPROVAL

        pending = client.get("/api/approvals").json()["pending"]
        approval = next(a for a in pending if a.get("action") and a["action"]["id"] == action.id)

        decide = client.post(
            f"/api/approvals/{approval['id']}/decide",
            json={"approved": True, "edited_payload": {"body": "LGTM after CI fix"}},
        )
        assert decide.status_code == 200, decide.text
        decided = decide.json()
        assert decided["action"]["state"] == C.ACTION_SUCCEEDED
        assert decided["action"]["payload"]["body"] == "LGTM after CI fix"
    finally:
        app.dependency_overrides.clear()


def test_slack_meeting_dm_replies_in_slack_not_email(db, user, monkeypatch):
    """A meeting request arriving in a Slack DM must confirm via Slack DM (bot), NEVER email."""
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "google_client_id", "goog-cid")
    monkeypatch.setattr(settings, "google_client_secret", "goog-secret")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-bot-dm")
    monkeypatch.setattr(settings, "slack_user_token", "xoxp-user-dm")

    goog = db.scalar(
        select(Integration).where(Integration.user_id == user.id, Integration.provider == "google_calendar")
    )
    if goog is None:
        goog = Integration(user_id=user.id, provider="google_calendar")
        db.add(goog)
    goog.mode = "live"
    goog.status = C.INTEGRATION_CONNECTED
    goog.account_email = "avery@northwind.dev"
    goog.encrypted_refresh_token = encrypt_token("goog-refresh-token")
    db.commit()

    posted: list[tuple[str, str, str]] = []
    cal_events: dict[str, dict] = {}

    def google_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "goog-access-token", "expires_in": 3600})
        if "/calendar/v3/calendars/primary/events" in url and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            ev_id = "gcal-slack-1"
            saved = {
                "id": ev_id,
                "summary": body.get("summary"),
                "start": body.get("start"),
                "end": body.get("end"),
                "attendees": body.get("attendees", []),
                "status": "confirmed",
            }
            cal_events[ev_id] = saved
            return httpx.Response(200, json=saved)
        if "/calendar/v3/calendars/primary/events/" in url and request.method == "GET":
            ev_id = url.rsplit("/", 1)[-1]
            if ev_id in cal_events:
                return httpx.Response(200, json=cal_events[ev_id])
            return httpx.Response(404)
        if "/calendar/v3/calendars/primary/events" in url and request.method == "GET":
            return httpx.Response(200, json={"items": []})
        if "/calendar/v3/freeBusy" in url:
            return httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
        return httpx.Response(404)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        auth = request.headers.get("Authorization", "")
        if path == "auth.test":
            return httpx.Response(200, json={"ok": True, "user_id": "U0BOT", "team": "Nightowl"})
        if path == "users.info":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "user": {
                        "id": "U09DEV",
                        "name": "devuser",
                        "profile": {"real_name": "Dev Patel", "email": "dev@northwind.dev"},
                    },
                },
            )
        if path == "chat.postMessage":
            body = json.loads(request.content.decode("utf-8"))
            posted.append((auth, body["channel"], body["text"]))
            return httpx.Response(
                200,
                json={"ok": True, "channel": body["channel"], "ts": "1764500010.000200"},
            )
        if path == "conversations.replies":
            last_text = posted[-1][2] if posted else ""
            return httpx.Response(
                200,
                json={"ok": True, "messages": [{"ts": "1764500010.000200", "text": last_text}]},
            )
        return httpx.Response(404)

    set_google_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(google_handler)))
    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        before_action_ids = {a["id"] for a in client.get("/api/actions").json()["actions"]}
        frame = {
            "type": "events_api",
            "payload": {
                "authorizations": [{"user_id": "U0BOT"}],
                "event": {
                    "type": "message",
                    "channel": "D09BOTDM",
                    "user": "U09DEV",
                    "text": "Can we meet tomorrow at 3pm for 30 minutes to sync on release?",
                    "ts": "1764500001.000100",
                },
            },
        }
        assert process_slack_socket_frame(frame) == 1
        db.expire_all()

        # Advance only newly created approvals from this Slack DM.
        approved_any = False
        for _ in range(4):
            db.expire_all()
            pending = [
                a
                for a in client.get("/api/approvals").json()["pending"]
                if a.get("action") and a["action"]["id"] not in before_action_ids
            ]
            if not pending:
                break
            approved_any = True
            cal_or_msg = pending[0]
            assert cal_or_msg["action"]["kind"] != C.ACTION_SEND_EMAIL
            resp = client.post(
                f"/api/approvals/{cal_or_msg['id']}/decide",
                json={"approved": True},
            )
            assert resp.status_code == 200, resp.text
        assert approved_any

        new_actions = [
            a
            for a in client.get("/api/actions").json()["actions"]
            if a["id"] not in before_action_ids
        ]
        assert not any(a["kind"] == C.ACTION_SEND_EMAIL for a in new_actions)
        slack_posts = [a for a in new_actions if a["kind"] == C.ACTION_POST_MESSAGE]
        assert slack_posts
        assert slack_posts[0]["state"] == C.ACTION_SUCCEEDED
        assert slack_posts[0]["payload"]["channel"] == "D09BOTDM"
        # Bot DM (`via_bot=True`) must send using bot token even when user token is configured.
        assert posted and posted[-1][0] == "Bearer xoxb-bot-dm"
        assert posted[-1][1] == "D09BOTDM"
    finally:
        set_google_http_factory(None)
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_bot_dm_and_conversations_open_send_as_bot(db, user, monkeypatch):
    """POST /api/integrations/slack/send with as_bot=True opens a bot DM via conversations.open when needed."""
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-bot-token")
    monkeypatch.setattr(settings, "slack_user_token", "xoxp-user-token")

    bot_posts: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        auth = request.headers.get("Authorization", "")
        is_user_tok = auth == "Bearer xoxp-user-token"
        if path == "auth.test":
            uid = "U0ME" if is_user_tok else "U0BOT"
            return httpx.Response(200, json={"ok": True, "user_id": uid, "team": "Nightowl"})
        if path == "conversations.list":
            if not is_user_tok:
                return httpx.Response(200, json={"ok": False, "error": "missing_scope"})
            return httpx.Response(
                200,
                json={"ok": True, "channels": [{"id": "D01HUMAN", "is_im": True, "user": "U01ALICE"}]},
            )
        if path == "conversations.history":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [{"type": "message", "user": "U01ALICE", "text": "Ping from Alice", "ts": "1764501000.000100"}],
                },
            )
        if path == "users.info":
            return httpx.Response(
                200,
                json={"ok": True, "user": {"id": "U01ALICE", "name": "alice", "profile": {"real_name": "Alice Kim"}}},
            )
        if path == "conversations.open":
            assert not is_user_tok
            return httpx.Response(200, json={"ok": True, "channel": {"id": "D09BOTDM"}})
        if path == "chat.postMessage":
            body = json.loads(request.content.decode("utf-8"))
            if not is_user_tok and body["channel"] == "D01HUMAN":
                return httpx.Response(200, json={"ok": False, "error": "channel_not_found"})
            if not is_user_tok:
                bot_posts.append((body["channel"], body["text"]))
            return httpx.Response(
                200,
                json={"ok": True, "channel": body["channel"], "ts": "1764501010.000200"},
            )
        if path == "conversations.replies":
            return httpx.Response(
                200,
                json={"ok": True, "messages": [{"ts": "1764501010.000200", "text": "Hey from @nightowl bot!"}]},
            )
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        assert client.post("/api/integrations/slack/sync").status_code == 200
        convs = client.get("/api/conversations").json()["conversations"]
        dm_conv = next(c for c in convs if c.get("slack_target") and c["slack_target"]["channel_id"] == "D01HUMAN")
        assert dm_conv["slack_target"]["slack_user_id"] == "U01ALICE"

        send_resp = client.post(
            "/api/integrations/slack/send",
            json={
                "channel": dm_conv["slack_target"]["channel_id"],
                "text": "Hey from @nightowl bot!",
                "slack_user_id": dm_conv["slack_target"]["slack_user_id"],
                "thread_ts": dm_conv["slack_target"]["thread_ts"],
                "as_bot": True,
                "conversation_id": dm_conv["id"],
            },
        )
        assert send_resp.status_code == 200, send_resp.text
        data = send_resp.json()
        assert data["ok"] is True
        assert data["sent_as"] == "bot"
        assert data["channel"] == "D09BOTDM"
        assert bot_posts == [("D09BOTDM", "Hey from @nightowl bot!")]

        updated = next(c for c in client.get("/api/conversations").json()["conversations"] if c["id"] == dm_conv["id"])
        assert any(m["direction"] == "outbound" and "Hey from @nightowl bot!" in m["body"] for m in updated["messages"])
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_followup_nudge_uses_slack_dm_instead_of_email(db, user, monkeypatch):
    """Overdue commitment originated in Slack must nudge via Slack post_message, not send_email."""
    monkeypatch.setattr(settings, "integration_mode", "mock")
    from app.db.models import Commitment
    from app.events.ingest import ingest
    from app.orchestrator import Orchestrator

    client = _client(db)
    try:
        before_com_ids = {c.id for c in db.scalars(select(Commitment).where(Commitment.user_id == user.id))}
        before_act_ids = {a["id"] for a in client.get("/api/actions").json()["actions"]}
        ev, _ = ingest(
            db,
            user,
            source="slack",
            payload={
                "id": "D77DM:1764502000.000100",
                "channel": "DM · Nina",
                "channel_id": "D77DM",
                "user": "nina@northwind.dev",
                "from_name": "Nina",
                "slack_user_id": "U77NINA",
                "via_bot": True,
                "ts": "2026-11-28T10:00:00Z",
                "raw_ts": "1764502000.000100",
                "thread_ts": "slack:D77DM:1764502000.000100",
                "root_ts": "1764502000.000100",
                "text": "I'll send the Q4 design deck over to you by Friday",
            },
        )
        db.commit()
        Orchestrator(db, user).process_event(ev)
        com = db.scalar(
            select(Commitment).where(
                Commitment.user_id == user.id,
                Commitment.id.notin_(before_com_ids),
            )
        )
        if com is None:
            from app.db.models import Message, Person

            msg = db.scalar(
                select(Message).where(
                    Message.user_id == user.id,
                    Message.source == "slack",
                    Message.external_id == "D77DM:1764502000.000100",
                )
            )
            person = db.scalar(select(Person).where(Person.user_id == user.id))
            com = Commitment(
                user_id=user.id,
                direction=C.COMMITMENT_OWED_TO_USER,
                description="Share the API keys",
                counterparty_person_id=person.id if person else None,
                status="pending",
                source_kind="message",
                source_id=msg.id if msg else None,
            )
            db.add(com)
            db.flush()
        com.direction = C.COMMITMENT_OWED_TO_USER
        db.commit()

        nudge_resp = client.post(f"/api/commitments/{com.id}/follow-up")
        assert nudge_resp.status_code == 200, nudge_resp.text

        new_pending = [
            a
            for a in client.get("/api/approvals").json()["pending"]
            if a.get("action") and a["action"]["id"] not in before_act_ids
        ]
        nudge_ap = next(a for a in new_pending if a["action"]["kind"] == C.ACTION_POST_MESSAGE)
        assert nudge_ap["action"]["payload"]["channel"] == "D77DM"
        assert not any(a["action"]["kind"] == C.ACTION_SEND_EMAIL for a in new_pending)
    finally:
        app.dependency_overrides.clear()


def test_slack_meeting_dm_without_google_calendar_still_replies_in_slack(db, user, monkeypatch):
    """When Google Calendar is disconnected, a Slack meeting DM still drafts and sends its Slack DM reply."""
    monkeypatch.setattr(settings, "integration_mode", "live")
    monkeypatch.setattr(settings, "slack_bot_token", "xoxb-bot-tok")
    monkeypatch.setattr(settings, "slack_user_token", "xoxp-user-tok")

    posted: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")[-1]
        auth = request.headers.get("Authorization", "")
        if path == "auth.test":
            return httpx.Response(200, json={"ok": True, "user_id": "U0ME", "team": "Nightowl"})
        if path == "conversations.list":
            if auth == "Bearer xoxb-bot-tok":
                return httpx.Response(200, json={"ok": False, "error": "missing_scope"})
            return httpx.Response(200, json={"ok": True, "channels": [{"id": "D01MEET", "is_im": True, "user": "U01RAHUL"}]})
        if path == "conversations.history":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {
                            "type": "message",
                            "user": "U01RAHUL",
                            "text": "Lets meet on 6 December from 10:00 PM",
                            "ts": "1764505000.000100",
                        }
                    ],
                },
            )
        if path == "users.info":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "user": {"id": "U01RAHUL", "name": "rahul", "profile": {"real_name": "Rahul", "email": "rahul@example.com"}},
                },
            )
        if path == "chat.postMessage":
            b = json.loads(request.content.decode("utf-8"))
            posted.append((auth, b["channel"], b["text"]))
            return httpx.Response(200, json={"ok": True, "channel": b["channel"], "ts": "1764505010.000200"})
        if path == "conversations.replies":
            txt = posted[-1][2] if posted else ""
            return httpx.Response(200, json={"ok": True, "messages": [{"ts": "1764505010.000200", "text": txt}]})
        return httpx.Response(404)

    set_slack_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    client = _client(db)
    try:
        before_act_ids = {a["id"] for a in client.get("/api/actions").json()["actions"]}
        sync_resp = client.post("/api/integrations/slack/sync")
        assert sync_resp.status_code == 200, sync_resp.text

        new_pending = [
            a
            for a in client.get("/api/approvals").json()["pending"]
            if a.get("action") and a["action"]["id"] not in before_act_ids
        ]
        assert len(new_pending) == 1
        ap = new_pending[0]
        assert ap["action"]["kind"] == C.ACTION_POST_MESSAGE
        assert ap["action"]["payload"]["channel"] == "D01MEET"
        assert "Google Calendar isn't connected" in ap["action"]["payload"]["text"]

        decide = client.post(f"/api/approvals/{ap['id']}/decide", json={"approved": True})
        assert decide.status_code == 200, decide.text
        assert decide.json()["action"]["state"] == C.ACTION_SUCCEEDED
        assert posted and posted[-1][1] == "D01MEET"

        new_actions = [a for a in client.get("/api/actions").json()["actions"] if a["id"] not in before_act_ids]
        assert not any(a["kind"] in (C.ACTION_SEND_EMAIL, C.ACTION_CREATE_EVENT) for a in new_actions)
    finally:
        set_slack_http_factory(None)
        app.dependency_overrides.clear()


def test_slack_dm_greeting_and_mention_propose_slack_reply(db, user, monkeypatch):
    """Direct Slack DMs and @nightowl mentions should propose a Slack reply instead of being ignored."""
    monkeypatch.setattr(settings, "integration_mode", "mock")
    from app.events.ingest import ingest
    from app.orchestrator import Orchestrator

    client = _client(db)
    try:
        before_act_ids = {a["id"] for a in client.get("/api/actions").json()["actions"]}
        ev, _ = ingest(
            db,
            user,
            source="slack",
            payload={
                "id": "D88PING:1764506000.000100",
                "channel": "DM · Rahul",
                "channel_id": "D88PING",
                "user": "rahul@example.com",
                "from_name": "Rahul",
                "slack_user_id": "U88RAHUL",
                "via_bot": False,
                "ts": "2026-11-30T10:00:00Z",
                "raw_ts": "1764506000.000100",
                "thread_ts": "slack:D88PING:1764506000.000100",
                "root_ts": "1764506000.000100",
                "text": "@nightowl hey",
            },
        )
        db.commit()
        res = Orchestrator(db, user).process_event(ev)
        assert res.workflow_status == C.WORKFLOW_AWAITING_APPROVAL

        new_pending = [
            a
            for a in client.get("/api/approvals").json()["pending"]
            if a.get("action") and a["action"]["id"] not in before_act_ids
        ]
        assert any(a["action"]["kind"] == C.ACTION_POST_MESSAGE and a["action"]["payload"]["channel"] == "D88PING" for a in new_pending)
        assert not any(a["action"]["kind"] == C.ACTION_SEND_EMAIL for a in new_pending)
    finally:
        app.dependency_overrides.clear()


def test_settings_auto_detects_groq_when_key_present(monkeypatch):
    from app.core.config.settings import Settings

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    auto = Settings(_env_file=None, groq_api_key="gsk_auto_test", llm_model="openai/gpt-oss-120b")
    assert auto.llm_provider == "groq"
    assert auto.llm_enabled is True
