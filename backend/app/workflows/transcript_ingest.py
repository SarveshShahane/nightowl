"""Post-meeting transcript and notes ingestion with prompt-guard scanning."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.context.resolver import resolve_project
from app.core import constants as C
from app.core.control import kill_switch_active
from app.core.security import prompt_guard
from app.core.security.isolation import assert_owner
from app.db.models import Commitment, Conversation, Decision, Meeting, Person, Project, Task, User
from app.intelligence import heuristic
from app.intelligence.memory import MemoryService
from app.intelligence.provider import CallBudget, get_provider
from app.intelligence.temporal import parse_deadline
from app.observability import audit

SPEAKER_LINE_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*)?([A-Za-z][A-Za-z0-9_ .]{1,40}):\s*(.+)$"
)
BULLET_ACTION_RE = re.compile(r"^(?:[-*]\s*)?(?:action|todo|next step|follow[- ]?up)\s*:\s*(.+)$", re.I)
BULLET_DECISION_RE = re.compile(r"^(?:[-*]\s*)?(?:decision|agreed|decided)\s*:\s*(.+)$", re.I)


def ingest_meeting_transcript(
    db: Session,
    user: User,
    *,
    transcript: str,
    meeting_id: str | None = None,
    project_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Scan, extract decisions/commitments/tasks from a post-meeting transcript, and persist outcomes."""
    if kill_switch_active(user, db):
        return {
            "blocked": True,
            "summary": "Kill switch is active; transcript ingestion paused.",
            "guard_notes": ["kill_switch_active"],
            "meeting": None,
            "decisions_created": [],
            "commitments_created": [],
            "tasks_created": [],
        }

    meeting = assert_owner(db.get(Meeting, meeting_id), user.id, what="meeting") if meeting_id else None

    guard = prompt_guard.scan(transcript)
    if guard.suspicious:
        audit.record(
            db,
            user.id,
            C.AUDIT_SECURITY,
            "Blocked suspicious instructions inside meeting transcript",
            detail={"meeting_id": meeting.id if meeting else None, "guard": guard.as_dict()},
            severity="critical",
        )
        db.commit()
        return {
            "blocked": True,
            "summary": "Transcript blocked: untrusted prompt injection content detected. No records created.",
            "guard_notes": guard.notes,
            "meeting": {"id": meeting.id, "title": meeting.title, "status": meeting.status} if meeting else None,
            "decisions_created": [],
            "commitments_created": [],
            "tasks_created": [],
        }

    cleaned = (guard.cleaned_text or transcript).strip()
    now = datetime.now(timezone.utc)

    project: Project | None = None
    if project_id:
        project = assert_owner(db.get(Project, project_id), user.id, what="project")
    elif meeting and meeting.project_id:
        project = db.get(Project, meeting.project_id)
    else:
        project = resolve_project(db, user, text=f"{title or ''} {cleaned}")

    if meeting is None:
        meeting = Meeting(
            user_id=user.id,
            title=(title or "Meeting notes").strip()[:250],
            project_id=project.id if project else None,
            starts_at=now,
            ends_at=now,
            timezone=user.timezone,
            status=C.MEETING_COMPLETED,
            briefing={},
        )
        db.add(meeting)
        db.flush()

    people = list(db.scalars(select(Person).where(Person.user_id == user.id)))
    people_by_token: dict[str, Person] = {}
    for p in people:
        people_by_token[p.name.lower()] = p
        people_by_token[p.name.split()[0].lower()] = p
    user_tokens = {user.name.lower(), user.name.split()[0].lower(), "you", "me"}

    decisions_out: list[str] = []
    commitments_out: list[str] = []
    tasks_out: list[str] = []

    seen_decisions: set[str] = set()
    seen_commitments: set[str] = set()
    seen_tasks: set[str] = set()

    # 1. Analyze whole transcript with active provider (heuristic or configured LLM).
    known_projects = [p.name for p in db.scalars(select(Project).where(Project.user_id == user.id))]
    provider = get_provider(CallBudget(max_calls=2), user_id=user.id)
    overall = provider.analyze(
        subject=meeting.title,
        body=cleaned,
        sender=user.email,
        now=now,
        timezone=user.timezone,
        direction="inbound",
        known_projects=known_projects,
    )

    if overall.decision and overall.decision.lower() not in seen_decisions:
        seen_decisions.add(overall.decision.lower())
        decisions_out.append(overall.decision)

    for task_sig in overall.tasks:
        key = task_sig.title.lower()
        if key not in seen_tasks:
            seen_tasks.add(key)
            tasks_out.append(task_sig.title)

    # 2. Extract speaker-attributed lines and explicit Decision:/Action: bullets deterministically.
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        speaker: str | None = None
        utterance = line
        if not BULLET_DECISION_RE.match(line) and not BULLET_ACTION_RE.match(line):
            m_speaker = SPEAKER_LINE_RE.match(line)
            if m_speaker:
                speaker = m_speaker.group(1).strip()
                utterance = m_speaker.group(2).strip()

        m_dec = BULLET_DECISION_RE.match(utterance)
        if m_dec:
            stmt = m_dec.group(1).strip()[:240]
            if stmt and stmt.lower() not in seen_decisions:
                seen_decisions.add(stmt.lower())
                decisions_out.append(stmt)
            continue

        m_act = BULLET_ACTION_RE.match(utterance)
        if m_act:
            act_text = m_act.group(1).strip()[:200]
            if act_text and act_text.lower() not in seen_tasks:
                seen_tasks.add(act_text.lower())
                tasks_out.append(act_text)

        speaker_low = (speaker or "").lower()
        direction = "outbound" if (speaker_low in user_tokens or not speaker) else "inbound"
        line_analysis = heuristic.analyze(
            subject=meeting.title,
            body=utterance,
            sender=speaker or user.email,
            now=now,
            timezone=user.timezone,
            direction=direction,
        )
        if line_analysis.decision and line_analysis.decision.lower() not in seen_decisions:
            seen_decisions.add(line_analysis.decision.lower())
            decisions_out.append(line_analysis.decision)

        counterparty = people_by_token.get(speaker_low) if speaker else None
        for com in line_analysis.commitments:
            desc = f"{speaker}: {com.description}" if speaker and speaker_low not in user_tokens else com.description
            if desc.lower() in seen_commitments:
                continue
            seen_commitments.add(desc.lower())
            db.add(
                Commitment(
                    user_id=user.id,
                    direction=com.direction,
                    description=desc[:240],
                    counterparty_person_id=counterparty.id if counterparty else None,
                    project_id=project.id if project else None,
                    deadline=com.deadline,
                    status="pending",
                    confidence=com.confidence,
                    source_kind="meeting",
                    source_id=meeting.id,
                )
            )
            commitments_out.append(desc[:240])

        for t_sig in line_analysis.tasks:
            if t_sig.title.lower() in seen_tasks:
                continue
            seen_tasks.add(t_sig.title.lower())
            tasks_out.append(t_sig.title)

    # Also keep overall commitments not captured line-by-line.
    for com in overall.commitments:
        if com.description.lower() not in seen_commitments and not any(
            com.description.lower() in existing.lower() for existing in seen_commitments
        ):
            seen_commitments.add(com.description.lower())
            db.add(
                Commitment(
                    user_id=user.id,
                    direction=com.direction,
                    description=com.description[:240],
                    project_id=project.id if project else None,
                    deadline=com.deadline,
                    status="pending",
                    confidence=com.confidence,
                    source_kind="meeting",
                    source_id=meeting.id,
                )
            )
            commitments_out.append(com.description[:240])

    # Persist deduplicated Decisions and Tasks.
    for stmt in decisions_out[:6]:
        db.add(
            Decision(
                user_id=user.id,
                project_id=project.id if project else None,
                statement=stmt[:300],
                status="confirmed",
                decided_at=now,
                confidence=0.85,
                source_kind="meeting",
                source_id=meeting.id,
            )
        )
    for task_title in tasks_out[:6]:
        due, _ = parse_deadline(task_title, now, user.timezone)
        db.add(
            Task(
                user_id=user.id,
                title=task_title[:250],
                project_id=project.id if project else None,
                owner_person_id=user.id,
                status=C.TASK_TODO,
                priority="normal",
                due_at=due,
                source_kind="meeting",
                source_id=meeting.id,
            )
        )

    meeting.status = C.MEETING_COMPLETED
    briefing = dict(meeting.briefing or {})
    briefing["outcomes"] = {
        "ingested_at": now.isoformat(),
        "decisions": decisions_out[:6],
        "commitments": commitments_out[:6],
        "tasks": tasks_out[:6],
        "notes_preview": cleaned[:500],
    }
    meeting.briefing = briefing
    flag_modified(meeting, "briefing")

    if meeting.conversation_id:
        conv = db.get(Conversation, meeting.conversation_id)
        if conv:
            conv.state = C.CONVERSATION_RESOLVED
            conv.last_activity_at = now
            conv.summary = f"Completed \"{meeting.title}\": {len(decisions_out)} decisions, {len(commitments_out)} commitments, {len(tasks_out)} tasks."

    MemoryService(db, user).write(
        layer=C.MEMORY_EPISODIC,
        kind="meeting_notes",
        subject=f"Meeting notes: {meeting.title}",
        content=(
            f"Captured from \"{meeting.title}\": "
            f"{len(decisions_out)} decisions, {len(commitments_out)} commitments, {len(tasks_out)} tasks."
        ),
        confidence=0.9,
        status=C.MEMORY_CONFIRMED,
        source_kind="meeting",
        source_id=meeting.id,
        related={"meeting_id": meeting.id, "project_id": project.id if project else None},
        tags=["meeting", "transcript"],
    )

    summary = (
        f"Processed notes for \"{meeting.title}\": "
        f"{len(decisions_out)} decisions, {len(commitments_out)} commitments, {len(tasks_out)} tasks."
    )
    audit.record(
        db,
        user.id,
        C.AUDIT_LEARN,
        summary,
        detail={
            "meeting_id": meeting.id,
            "decisions": len(decisions_out),
            "commitments": len(commitments_out),
            "tasks": len(tasks_out),
            "hidden_stripped": guard.hidden_stripped,
        },
        actor="user",
    )
    db.commit()

    return {
        "blocked": False,
        "summary": summary,
        "guard_notes": guard.notes,
        "meeting": {"id": meeting.id, "title": meeting.title, "status": meeting.status},
        "decisions_created": decisions_out[:6],
        "commitments_created": commitments_out[:6],
        "tasks_created": tasks_out[:6],
    }
