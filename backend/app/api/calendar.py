"""Calendar intelligence endpoints."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.schemas import TranscriptIngestRequest
from app.api.serializers import Lookups, dt, meeting_out
from app.context.resolver import busy_blocks
from app.core import constants as C
from app.db.models import Meeting, User
from app.db.session import get_db
from app.intelligence.scheduling import find_slots
from app.workflows.transcript_ingest import ingest_meeting_transcript

router = APIRouter(tags=["calendar"])


@router.get("/calendar")
def calendar(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    days: int = Query(default=14, le=60),
):
    lookups = Lookups(db, user)
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(days=days)

    meetings = [
        meeting_out(meeting, lookups)
        for meeting in db.scalars(
            select(Meeting)
            .where(
                Meeting.user_id == user.id,
                Meeting.status.in_([C.MEETING_SCHEDULED, C.MEETING_PROPOSED, C.MEETING_COMPLETED]),
            )
            .order_by(Meeting.starts_at)
        )
        if meeting.starts_at and _utc(meeting.starts_at) <= horizon
    ]

    blocks = [
        {
            "starts_at": dt(block.start),
            "ends_at": dt(block.end),
            "label": block.label,
            "kind": block.kind,
        }
        for block in busy_blocks(db, user, horizon_days=days)
    ]

    suggestions = find_slots(
        now=now,
        timezone_name=user.timezone,
        working_hours_start=user.working_hours_start,
        working_hours_end=user.working_hours_end,
        duration_minutes=45,
        busy=busy_blocks(db, user, horizon_days=days),
        limit=4,
    )

    return {
        "timezone": user.timezone,
        "working_hours": {"start": user.working_hours_start, "end": user.working_hours_end},
        "meetings": meetings,
        "busy_blocks": blocks,
        "suggested_slots": [slot.as_dict() for slot in suggestions],
    }


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@router.post("/calendar/meetings/{meeting_id}/transcript")
def ingest_transcript_for_meeting(
    meeting_id: str,
    body: TranscriptIngestRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Ingest post-meeting notes/transcript for an existing meeting and extract outcomes."""
    res = ingest_meeting_transcript(
        db,
        user,
        transcript=body.transcript,
        meeting_id=meeting_id,
        project_id=body.project_id,
        title=body.title,
    )
    if res["blocked"]:
        raise HTTPException(status_code=409, detail=res["summary"])
    return res


@router.post("/calendar/transcripts")
def ingest_adhoc_transcript(
    body: TranscriptIngestRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Ingest ad-hoc meeting notes/transcript without a pre-existing calendar record."""
    res = ingest_meeting_transcript(
        db,
        user,
        transcript=body.transcript,
        project_id=body.project_id,
        title=body.title,
    )
    if res["blocked"]:
        raise HTTPException(status_code=409, detail=res["summary"])
    return res
