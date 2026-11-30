"""Communication intelligence endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.schemas import WorkspaceQuestionRequest
from app.api.serializers import Lookups, conversation_out, event_out, message_out
from app.core.security.isolation import assert_owner
from app.db.models import Conversation, Event, Message, Project, User
from app.db.session import get_db
from app.intelligence.qa import answer_workspace_question

router = APIRouter(tags=["communications"])


@router.get("/conversations")
def list_conversations(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    state: str | None = Query(default=None),
):
    lookups = Lookups(db, user)
    stmt = (
        select(Conversation)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.last_activity_at.desc())
    )
    if state:
        stmt = stmt.where(Conversation.state == state)

    conversations = []
    for conversation in db.scalars(stmt):
        messages = list(
            db.scalars(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.sent_at)
            )
        )
        conversations.append(conversation_out(conversation, messages, lookups))
    projects = [
        {"id": p.id, "name": p.name, "status": p.status}
        for p in db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.name))
    ]
    return {"conversations": conversations, "count": len(conversations), "projects": projects}


@router.post("/conversations/ask")
def ask_workspace(
    body: WorkspaceQuestionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Multi-turn, evidence-backed Q&A across conversations, tasks, commitments, decisions, and memory."""
    return answer_workspace_question(
        db,
        user,
        question=body.question,
        project_id=body.project_id,
        history=body.history,
    )


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    conversation = assert_owner(db.get(Conversation, conversation_id), user.id, what="conversation")
    lookups = Lookups(db, user)
    messages = list(
        db.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.sent_at)
        )
    )
    return conversation_out(conversation, messages, lookups)


@router.get("/messages")
def list_messages(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    limit: int = Query(default=50, le=200),
):
    lookups = Lookups(db, user)
    messages = db.scalars(
        select(Message)
        .where(Message.user_id == user.id)
        .order_by(Message.sent_at.desc())
        .limit(limit)
    )
    return {"messages": [message_out(message, lookups) for message in messages]}


@router.get("/events")
def list_events(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    limit: int = Query(default=50, le=200),
):
    events = db.scalars(
        select(Event)
        .where(Event.user_id == user.id)
        .order_by(Event.occurred_at.desc())
        .limit(limit)
    )
    return {"events": [event_out(event) for event in events]}


@router.get("/events/{event_id}")
def get_event(event_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    event = assert_owner(db.get(Event, event_id), user.id, what="event")
    return event_out(event)
