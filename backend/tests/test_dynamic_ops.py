"""Tests for dynamic multi-domain planning & autonomous ops across GitHub, Slack, Email, Tasks, and Memory."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from app.core import constants as C
from app.core.config.settings import settings
from app.db.models import Action, Memory, Task, Workflow
from app.events.ingest import ingest
from app.integrations.base import ExternalEffect
from app.orchestrator import Orchestrator
from app.workflows.registry import DYNAMIC_OPS


def test_dynamic_ops_github_pr_and_ci_failure_create_verified_tasks_without_meetings(db, user):
    pr_ev, _ = ingest(
        db,
        user,
        source="github",
        payload={
            "id": "gh:SarveshShahane/CP_Challenge_2026:pr:1",
            "repo": "SarveshShahane/CP_Challenge_2026",
            "number": 1,
            "author": "Rahul3106",
            "title": "SarveshShahane/CP_Challenge_2026#1: Add README for CP Challenge 2026",
            "body": "Added setup docs and deployment schedule notes.",
            "state": "open",
            "direction": "inbound",
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    ci_ev, _ = ingest(
        db,
        user,
        source="github",
        payload={
            "id": "notif:ci-99",
            "repo": "SarveshShahane/contrack",
            "author": "SarveshShahane/contrack",
            "title": "SarveshShahane/contrack: Deploy Contest Worker workflow run failed for main branch",
            "body": "[ci_activity] Deploy Contest Worker workflow run failed for main branch",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "event_type": "github.checksuite",
        },
    )
    db.commit()

    before_action_ids = {a.id for a in db.scalars(select(Action).where(Action.user_id == user.id))}
    pr_res = Orchestrator(db, user).process_event(pr_ev)
    ci_res = Orchestrator(db, user).process_event(ci_ev)
    db.commit()

    assert pr_res.workflow_id is not None
    assert ci_res.workflow_id is not None
    assert db.get(Workflow, pr_res.workflow_id).kind == DYNAMIC_OPS
    assert db.get(Workflow, ci_res.workflow_id).kind == DYNAMIC_OPS

    tasks = list(db.scalars(select(Task).where(Task.user_id == user.id)))
    titles = [t.title for t in tasks]
    assert any("Review PR:" in t and "Add README for CP Challenge 2026" in t for t in titles)
    assert any("Investigate CI failure:" in t and "Deploy Contest Worker" in t for t in titles)

    new_actions = [
        a for a in db.scalars(select(Action).where(Action.user_id == user.id)) if a.id not in before_action_ids
    ]
    assert any(a.kind == C.ACTION_CREATE_TASK and a.state == C.ACTION_SUCCEEDED and a.verification.get("verified") for a in new_actions)
    assert not any(a.kind in (C.ACTION_CREATE_EVENT, C.ACTION_SEND_EMAIL) for a in new_actions)


def test_dynamic_ops_decision_remembers_and_task_request_replies_channel_native(db, user):
    dec_ev, _ = ingest(
        db,
        user,
        source="slack",
        payload={
            "id": "C01ENG:1764500001.000100",
            "channel": "#eng-api",
            "channel_id": "C01ENG",
            "user": "@priya",
            "from_name": "Priya Raman",
            "text": "We decided to keep SQLite for local mode and defer Redis clustering to v2.",
            "ts": datetime.now(timezone.utc).isoformat(),
            "thread_ts": "slack:C01ENG:1764500001.000100",
        },
    )
    task_ev, _ = ingest(
        db,
        user,
        source="slack",
        payload={
            "id": "C01ENG:1764500002.000200",
            "channel": "#eng-api",
            "channel_id": "C01ENG",
            "user": "@priya",
            "from_name": "Priya Raman",
            "text": "Please update the webhook retry runbook before Friday.",
            "ts": datetime.now(timezone.utc).isoformat(),
            "raw_ts": "1764500002.000200",
            "root_ts": "1764500002.000200",
            "thread_ts": "slack:C01ENG:1764500002.000200",
        },
    )
    db.commit()

    dec_res = Orchestrator(db, user).process_event(dec_ev)
    task_res = Orchestrator(db, user).process_event(task_ev)
    db.commit()

    assert db.get(Workflow, dec_res.workflow_id).kind == DYNAMIC_OPS
    assert db.get(Workflow, task_res.workflow_id).kind == DYNAMIC_OPS

    memories = list(db.scalars(select(Memory).where(Memory.user_id == user.id, Memory.status != C.MEMORY_DELETED)))
    assert any("SQLite" in m.content for m in memories)

    remember_actions = [
        a for a in db.scalars(select(Action).where(Action.user_id == user.id, Action.kind == C.ACTION_REMEMBER))
    ]
    assert remember_actions and remember_actions[-1].state == C.ACTION_SUCCEEDED
    assert remember_actions[-1].verification.get("verified") is True

    # Task assignment without '?' creates a task and prepares a channel-native Slack reply (not an email with "Best,").
    tasks = [t.title for t in db.scalars(select(Task).where(Task.user_id == user.id))]
    assert any("webhook retry runbook" in title.lower() for title in tasks)

    post_action = db.scalar(
        select(Action)
        .where(Action.user_id == user.id, Action.workflow_id == task_res.workflow_id, Action.kind == C.ACTION_POST_MESSAGE)
    )
    assert post_action is not None
    assert post_action.payload["channel"] == "C01ENG"
    assert "Best," not in post_action.payload["text"]


def test_llm_dynamic_ops_cross_channel_action_and_no_meeting_leak(open_policies, db, monkeypatch):
    user = open_policies
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_api_key", "test-openai-key")
    monkeypatch.setattr(settings, "llm_pre_filter", False)

    def fake_post(*args, **kwargs):
        llm_json = {
            "intent": "task_assignment",
            "confidence": 0.91,
            "urgency": "high",
            "requires_response": True,
            "rationale": ["Production queue backlog needs an ops alert and tracking task."],
            "evidence": ["Queue backlog hit 500 messages after webhook sync"],
            "meeting": None,
            "commitments": [],
            "tasks": [
                {
                    "title": "Drain production webhook backlog",
                    "owner": "user",
                    "due_at": None,
                    "confidence": 0.92,
                    "evidence": "Queue backlog hit 500",
                }
            ],
            "decision": None,
            "memory_notes": [
                {
                    "subject": "Webhook queue threshold",
                    "content": "Ops backlog alert triggers at 500 queued events during sync.",
                    "kind": "fact",
                }
            ],
            "suggested_actions": [
                {
                    "kind": "create_task",
                    "title": "Drain production webhook backlog",
                    "body": "Investigate worker latency and clear 500 queued events.",
                    "priority": "high",
                    "reason": "Direct ops incident",
                },
                {
                    "kind": "post_message",
                    "title": "Alert #ops channel",
                    "channel": "#ops",
                    "body": "Heads up: investigating 500-event webhook sync backlog now.",
                    "priority": "high",
                    "reason": "Notify ops channel",
                },
            ],
            "reply_draft": "Investigating the 500-event webhook backlog now.",
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(llm_json)}}]},
            request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"),
        )

    monkeypatch.setattr(httpx, "post", fake_post)

    ev, _ = ingest(
        db,
        user,
        source="gmail",
        payload={
            "id": "ops-alert-1",
            "from": "priya@northwind.dev",
            "subject": "Production webhook sync alert",
            "body": "Hey, the webhook sync queue backlog hit 500 messages — can you handle it?",
            "thread_id": "thr-ops-alert",
        },
    )
    db.commit()

    res = Orchestrator(db, user).process_event(ev)
    db.commit()

    wf = db.get(Workflow, res.workflow_id)
    assert wf is not None and wf.kind == DYNAMIC_OPS
    assert wf.context["analysis"]["meeting"] is None

    # Cross-channel post_message to #ops was proposed cleanly (never hijacked into meeting_lifecycle).
    ops_msg = db.scalar(
        select(Action).where(Action.user_id == user.id, Action.workflow_id == wf.id, Action.kind == C.ACTION_POST_MESSAGE)
    )
    assert ops_msg is not None
    assert ops_msg.payload["channel"] == "#ops"
    assert "500-event webhook sync backlog" in ops_msg.payload["text"]
    assert not any(
        a.kind == C.ACTION_CREATE_EVENT
        for a in db.scalars(select(Action).where(Action.workflow_id == wf.id))
    )
