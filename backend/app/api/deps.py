"""Shared FastAPI dependencies.

There is one local user, but every request still resolves a user and every query
is scoped to that user id, so multi-tenancy is a deployment detail rather than a
rewrite.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.execution.engine import ExecutionEngine
from app.intelligence.memory import MemoryService
from app.orchestrator import Orchestrator


def current_user(db: Session = Depends(get_db)) -> User:
    user = db.scalar(select(User).order_by(User.created_at))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No user found. Run `python -m app.seed` to create the demo account.",
        )
    return user


def execution_engine(
    db: Session = Depends(get_db), user: User = Depends(current_user)
) -> ExecutionEngine:
    return ExecutionEngine(db, user)


def memory_service(
    db: Session = Depends(get_db), user: User = Depends(current_user)
) -> MemoryService:
    return MemoryService(db, user)


def orchestrator(
    db: Session = Depends(get_db), user: User = Depends(current_user)
) -> Orchestrator:
    return Orchestrator(db, user)
