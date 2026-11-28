"""Memory inspection, correction and deletion.

Users can see what NightOwl believes, where it learned it, how confident it is,
and change or remove it. That is a product requirement, not an admin tool.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user, memory_service
from app.api.schemas import MemoryCorrection
from app.api.serializers import Lookups, memory_out
from app.core import constants as C
from app.core.security.isolation import assert_owner
from app.db.models import Memory, User
from app.db.session import get_db
from app.intelligence.memory import MemoryService

router = APIRouter(tags=["memory"])


@router.get("/memory")
def list_memory(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    layer: str | None = Query(default=None),
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=100, le=500),
):
    lookups = Lookups(db, user)
    stmt = select(Memory).where(Memory.user_id == user.id, Memory.status != C.MEMORY_DELETED)
    if layer:
        stmt = stmt.where(Memory.layer == layer)
    if status:
        stmt = stmt.where(Memory.status == status)

    if q:
        service = MemoryService(db, user)
        ranked = [
            {"memory": item["memory"], "score": item["score"]}
            for item in service.recall(q, limit=limit)
        ]
        return {
            "memories": [
                {**memory_out(item["memory"], lookups), "score": item["score"]}
                for item in ranked
            ],
            "counts_by_layer": _counts(db, user),
            "query": q,
        }

    memories = [
        memory_out(memory, lookups)
        for memory in db.scalars(stmt.order_by(Memory.updated_at.desc()).limit(limit))
    ]
    return {"memories": memories, "counts_by_layer": _counts(db, user)}


@router.post("/memory/{memory_id}/correct")
def correct_memory(
    memory_id: str,
    body: MemoryCorrection,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    service: MemoryService = Depends(memory_service),
):
    assert_owner(db.get(Memory, memory_id), user.id, what="memory")
    memory = service.correct(memory_id, content=body.content, note=body.note)
    db.commit()
    return memory_out(memory, Lookups(db, user))


@router.post("/memory/{memory_id}/confirm")
def confirm_memory(
    memory_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    service: MemoryService = Depends(memory_service),
):
    assert_owner(db.get(Memory, memory_id), user.id, what="memory")
    memory = service.confirm(memory_id)
    db.commit()
    return memory_out(memory, Lookups(db, user))


@router.delete("/memory/{memory_id}")
def delete_memory(
    memory_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
    service: MemoryService = Depends(memory_service),
):
    assert_owner(db.get(Memory, memory_id), user.id, what="memory")
    service.delete(memory_id)
    db.commit()
    return {"deleted": memory_id}


def _counts(db: Session, user: User) -> dict[str, int]:
    counts = {layer: 0 for layer in C.MEMORY_LAYERS}
    for memory in db.scalars(
        select(Memory).where(Memory.user_id == user.id, Memory.status != C.MEMORY_DELETED)
    ):
        counts[memory.layer] = counts.get(memory.layer, 0) + 1
    return counts
