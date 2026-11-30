"""Phase 3 tests: Track 1 workflows, temporal/NLU upgrades, external calendar sync, and digest."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.context.resolver import busy_blocks, resolve_conversation
from app.core import constants as C
from app.db.models import Action, Approval, Commitment, Conversation, ExternalRecord, Meeting, Person, Workflow
from app.db.session import get_db
from app.events.ingest import ingest
from app.execution.engine import ExecutionEngine
from app.intelligence.heuristic import analyze
from app.intelligence.temporal import parse_deadline, parse_window
from app.main import app
from app.orchestrator import Orchestrator
from app.worker import tick
from app.workflows.registry import FOLLOWUP_NUDGE, INBOX_REPLY, MEETING_CHANGE, get_runtime


def _email(subject: str, body: str, *, sender: str = "priya@northwind.dev", ext_id: str, thread_id: str):
    return {
        "id": ext_id,
        "from": sender,
        "to": ["avery@northwind.dev"],
        "subject": subject,
        "body": body,
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "thread_id": thread_id,
        "attachments": [],
        "direction": "inbound",
    }


def _client(db):
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def test_thread_key_correlation_across_replies(db, user):
    ev1, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email("Q4 Launch Plan", "Can we review the launch milestones?", ext_id="corr-1", thread_id="thr-100"),
    )
    ev2, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email("Re: Q4 Launch Plan", "Sounds good, let's check Friday.", ext_id="corr-2", thread_id="thr-101"),
    )
    ev3, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email("Updated Agenda", "Adding billing readiness to our notes.", ext_id="corr-3", thread_id="thr-101"),
    )
    db.flush()

    priya = db.scalar(select(Person).where(Person.user_id == user.id, Person.name.ilike("%priya%")))
    c1 = resolve_conversation(db, user, event=ev1, person=priya, project=None, subject="Q4 Launch Plan")
    c2 = resolve_conversation(db, user, event=ev2, person=priya, project=None, subject="Re: Q4 Launch Plan")
    c3 = resolve_conversation(db, user, event=ev3, person=priya, project=None, subject="Updated Agenda")

    assert c1.id == c2.id == c3.id
    assert "thr-100" in (c3.thread_keys or [])
    assert "thr-101" in (c3.thread_keys or [])


def test_external_calendar_busy_blocks_merged(db, user):
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=15, minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    db.add(
        ExternalRecord(
            provider="google_calendar",
            kind=C.ACTION_CREATE_EVENT,
            external_id="evt-ext-busy-1",
            idempotency_key="ext-busy-1",
            payload={
                "title": "Board Prep External",
                "starts_at": start.isoformat(),
                "ends_at": end.isoformat(),
                "status": "confirmed",
            },
        )
    )
    db.commit()

    blocks = busy_blocks(db, user, horizon_days=10)
    assert any(b.label == "Board Prep External" and b.kind == "external_calendar" for b in blocks)
    # Excluding by external_id omits it (used when rescheduling the event itself).
    filtered = busy_blocks(db, user, horizon_days=10, exclude_meeting_id="evt-ext-busy-1")
    assert not any(b.label == "Board Prep External" for b in filtered)


def test_numeric_and_end_of_month_temporal_parsing():
    now = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    iso_win = parse_window("Can we sync 2026-12-18 at 2:30pm?", now, "America/New_York")
    assert iso_win is not None
    assert iso_win.start.astimezone(timezone.utc).day == 18

    slash_win = parse_window("How about 12/22 at 10am?", now, "America/New_York")
    assert slash_win is not None
    assert slash_win.start.month == 12 and slash_win.start.day == 22

    eow, eow_conf = parse_deadline("Please share the brief by end of week.", now, "America/New_York")
    assert eow is not None and eow.weekday() == 4 and eow_conf > 0.3

    eom, eom_conf = parse_deadline("Budget signoff needed by end of month.", now, "America/New_York")
    assert eom is not None and eom.day == 31 and eom_conf >= 0.4


def test_meeting_reschedule_workflow_updates_event_after_approval(open_policies, db):
    user = open_policies
    # 1. Book an initial meeting.
    ev1, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email(
            "API Integration Sync",
            "Hi Avery, can we meet December 9 at 2pm to review the API?",
            ext_id="resched-1",
            thread_id="thr-resched",
        ),
    )
    db.commit()
    res1 = Orchestrator(db, user).process_event(ev1)
    assert res1.workflow_status == C.WORKFLOW_COMPLETED

    meeting = db.scalar(select(Meeting).where(Meeting.conversation_id.isnot(None)))
    assert meeting is not None and meeting.external_id
    old_start = meeting.starts_at

    # 2. Request a reschedule in the same conversation.
    ev2, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email(
            "Re: API Integration Sync",
            "Can we reschedule our API Integration Sync to December 12 at 3pm?",
            ext_id="resched-2",
            thread_id="thr-resched",
        ),
    )
    db.commit()
    res2 = Orchestrator(db, user).process_event(ev2)
    assert res2.intent == C.INTENT_MEETING_RESCHEDULE
    assert res2.workflow_id is not None

    wf = db.get(Workflow, res2.workflow_id)
    assert wf is not None and wf.kind == MEETING_CHANGE
    assert res2.workflow_status == C.WORKFLOW_AWAITING_APPROVAL

    # Approve the calendar update via API and ensure the event and mirror update.
    approval = db.scalar(
        select(Approval).where(Approval.workflow_id == wf.id, Approval.decision.is_(None))
    )
    assert approval is not None

    client = _client(db)
    try:
        resp = client.post(
            f"/api/approvals/{approval.id}/decide",
            json={"approved": True, "note": "Approve reschedule"},
        )
        assert resp.status_code == 200
        # If the outbound notice email also gated on approval, approve it too.
        notice_approval = db.scalar(
            select(Approval).where(Approval.workflow_id == wf.id, Approval.decision.is_(None))
        )
        if notice_approval:
            resp2 = client.post(
                f"/api/approvals/{notice_approval.id}/decide",
                json={"approved": True, "note": "Approve reschedule notice"},
            )
            assert resp2.status_code == 200
    finally:
        app.dependency_overrides.clear()

    db.refresh(meeting)
    db.refresh(wf)
    assert meeting.starts_at != old_start
    assert meeting.verification_state == "verified"
    assert wf.status == C.WORKFLOW_COMPLETED

    ext = db.scalar(
        select(ExternalRecord).where(
            ExternalRecord.provider == "google_calendar",
            ExternalRecord.kind == C.ACTION_CREATE_EVENT,
            ExternalRecord.external_id == meeting.external_id,
        )
    )
    assert ext is not None
    assert datetime.fromisoformat(ext.payload["starts_at"]).replace(tzinfo=None) == meeting.starts_at.replace(tzinfo=None)


def test_multi_party_cancellation_requires_high_risk_approval(open_policies, db):
    user = open_policies
    priya = db.scalar(select(Person).where(Person.user_id == user.id, Person.name.ilike("%priya%")))
    assert priya is not None
    other = Person(
        user_id=user.id,
        name="Jordan Lee",
        emails=["jordan@northwind.dev"],
        timezone="America/New_York",
        relationship="teammate",
    )
    db.add(other)
    db.flush()

    start = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    meeting = Meeting(
        user_id=user.id,
        title="Architecture Review",
        starts_at=start,
        ends_at=start + timedelta(minutes=45),
        timezone="UTC",
        attendee_person_ids=[priya.id, other.id],
        status=C.MEETING_SCHEDULED,
        external_provider="google_calendar",
        external_id="evt-multi-cancel",
    )
    db.add(meeting)
    db.add(
        ExternalRecord(
            provider="google_calendar",
            kind=C.ACTION_CREATE_EVENT,
            external_id="evt-multi-cancel",
            idempotency_key="seed-multi-cancel",
            payload={
                "title": "Architecture Review",
                "starts_at": start.isoformat(),
                "ends_at": (start + timedelta(minutes=45)).isoformat(),
                "status": "confirmed",
            },
        )
    )
    db.commit()

    ev, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email(
            "Architecture Review",
            "Sorry all, I won't be able to make our Architecture Review call — we need to cancel it.",
            ext_id="cancel-1",
            thread_id="thr-cancel",
        ),
    )
    db.commit()

    res = Orchestrator(db, user).process_event(ev)
    assert res.intent == C.INTENT_MEETING_CANCEL
    assert res.workflow_status == C.WORKFLOW_AWAITING_APPROVAL

    cancel_action = db.scalar(select(Action).where(Action.kind == C.ACTION_CANCEL_EVENT))
    assert cancel_action is not None
    assert cancel_action.risk == C.RISK_HIGH
    assert "risk.multi_party_cancellation" in (cancel_action.policy_reasons or [])

    approval = db.scalar(select(Approval).where(Approval.action_id == cancel_action.id))
    assert approval is not None
    ExecutionEngine(db, user).decide(approval.id, approved=True, decided_by=user.email)
    wf = db.get(Workflow, res.workflow_id)
    assert wf is not None
    wf = get_runtime().run(db, wf, user)
    if wf.status == C.WORKFLOW_AWAITING_APPROVAL:
        notice_approval = db.scalar(
            select(Approval).where(Approval.workflow_id == wf.id, Approval.decision.is_(None))
        )
        if notice_approval:
            ExecutionEngine(db, user).decide(notice_approval.id, approved=True, decided_by=user.email)
            wf = get_runtime().run(db, wf, user)
    db.commit()

    db.refresh(meeting)
    assert wf.status == C.WORKFLOW_COMPLETED
    assert meeting.status == C.MEETING_CANCELLED

    ext = db.scalar(
        select(ExternalRecord).where(
            ExternalRecord.provider == "google_calendar",
            ExternalRecord.kind == C.ACTION_CREATE_EVENT,
            ExternalRecord.external_id == "evt-multi-cancel",
        )
    )
    assert ext is not None and ext.payload.get("status") == "cancelled"


def test_inbox_reply_routine_ack_and_question(open_policies, db):
    user = open_policies

    # 1. Meeting confirmation executes autonomously as a routine ack under open_policies.
    ack_ev, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email(
            "Re: API Review",
            "Confirmed for December 9 at 2pm — works for me, see you then!",
            ext_id="ack-1",
            thread_id="thr-ack",
        ),
    )
    db.commit()
    ack_res = Orchestrator(db, user).process_event(ack_ev)
    assert ack_res.intent == C.INTENT_MEETING_CONFIRM
    assert ack_res.workflow_status == C.WORKFLOW_COMPLETED

    # 2. Question pauses at approval before sending an external substantive reply.
    q_ev, _ = ingest(
        db,
        user,
        source="gmail",
        payload=_email(
            "Launch readiness question",
            "What did we decide on the Q4 launch checklist, and what is the current status?",
            ext_id="q-1",
            thread_id="thr-q1",
        ),
    )
    db.commit()
    q_res = Orchestrator(db, user).process_event(q_ev)
    assert q_res.intent == C.INTENT_QUESTION
    assert q_res.workflow_id is not None
    q_wf = db.get(Workflow, q_res.workflow_id)
    assert q_wf is not None and q_wf.kind == INBOX_REPLY
    assert q_res.workflow_status == C.WORKFLOW_AWAITING_APPROVAL


def test_followup_nudge_worker_cooldown_and_manual_endpoint(open_policies, db):
    user = open_policies
    priya = db.scalar(select(Person).where(Person.user_id == user.id, Person.name.ilike("%priya%")))
    assert priya is not None

    past = datetime.now(timezone.utc) - timedelta(days=2)
    commitment = Commitment(
        user_id=user.id,
        direction=C.COMMITMENT_OWED_TO_USER,
        description="Send final SOC2 vendor evidence",
        counterparty_person_id=priya.id,
        deadline=past,
        status="pending",
        confidence=0.9,
        source_kind="message",
    )
    db.add(commitment)
    db.commit()

    # Worker tick marks commitment overdue and starts FOLLOWUP_NUDGE workflow.
    summary1 = tick(db)
    assert summary1["commitments_overdue"] >= 1
    assert summary1["followups_triggered"] >= 1

    wf = db.scalar(
        select(Workflow).where(
            Workflow.kind == FOLLOWUP_NUDGE,
            Workflow.correlation_id == f"nudge:{commitment.id}",
        )
    )
    assert wf is not None

    # Approve the nudge email so nudge_count becomes 1 & last_nudged_at is populated.
    approval = db.scalar(
        select(Approval).where(Approval.workflow_id == wf.id, Approval.decision.is_(None))
    )
    assert approval is not None
    ExecutionEngine(db, user).decide(approval.id, approved=True, decided_by=user.email)
    get_runtime().run(db, wf, user)
    db.commit()
    db.refresh(commitment)
    assert commitment.nudge_count == 1
    assert commitment.last_nudged_at is not None

    # Immediate second tick respects the 48h cooldown and does NOT trigger another nudge.
    summary2 = tick(db)
    assert summary2["followups_triggered"] == 0

    # Manual endpoint allows explicit user-triggered follow-up even within cooldown.
    client = _client(db)
    try:
        resp = client.post(f"/api/commitments/{commitment.id}/follow-up")
        assert resp.status_code == 200
        body = resp.json()
        assert body["workflow_id"] != wf.id
    finally:
        app.dependency_overrides.clear()


def test_daily_digest_endpoint(db, user):
    client = _client(db)
    try:
        resp = client.get("/api/overview/digest")
        assert resp.status_code == 200
        data = resp.json()
        assert "meetings_today" in data
        assert "overdue_commitments" in data
        assert "priority_tasks" in data
        assert "pending_approvals" in data
        assert "Daily Digest" in data["summary"]
    finally:
        app.dependency_overrides.clear()


def test_reschedule_and_cancel_heuristic_do_not_create_false_commitments():
    now = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
    res_a = analyze(
        subject="Sync",
        body="Can you reschedule our Friday sync to Monday at 3pm?",
        sender="priya@northwind.dev",
        now=now,
        timezone="UTC",
        direction="inbound",
    )
    assert res_a.intent == C.INTENT_MEETING_RESCHEDULE
    assert res_a.commitments == []

    res_b = analyze(
        subject="Subscription billing",
        body="Can you cancel our software subscription before renewal?",
        sender="ops@northwind.dev",
        now=now,
        timezone="UTC",
        direction="inbound",
    )
    assert res_b.intent != C.INTENT_MEETING_CANCEL
