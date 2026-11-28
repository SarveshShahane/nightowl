"""Structured memory with evidence and conflict preservation.

Three rules this module exists to enforce:

  1. Nothing enters memory without a source and a confidence.
  2. When two sources disagree, both are kept and the disagreement is visible.
     NightOwl never "resolves" a contradiction by writing over the older row.
  3. Users can correct and delete. Correction is itself an auditable fact.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import constants as C
from app.db.models import Memory, User
from app.intelligence.heuristic import cosine, embed
from app.observability import audit


class MemoryService:
    def __init__(self, db: Session, user: User):
        self.db = db
        self.user = user

    # ------------------------------------------------------------------
    def write(
        self,
        *,
        layer: str,
        kind: str,
        subject: str,
        content: str,
        confidence: float,
        status: str = C.MEMORY_INFERRED,
        source_kind: str = "message",
        source_id: str | None = None,
        related: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        valid_until: datetime | None = None,
    ) -> Memory:
        if layer not in C.MEMORY_LAYERS:
            raise ValueError(f"unknown memory layer {layer}")

        conflicts = self._find_conflicts(kind, subject, content)

        memory = Memory(
            user_id=self.user.id,
            layer=layer,
            kind=kind,
            subject=subject[:255],
            content=content,
            confidence=confidence,
            status=status,
            source_kind=source_kind,
            source_id=source_id,
            related_ids=related or {},
            tags=tags or [],
            valid_until=valid_until,
            embedding=embed(f"{subject} {content}"),
            last_verified_at=datetime.now(timezone.utc),
        )

        if conflicts:
            # Preserve the disagreement instead of overwriting it.
            memory.status = C.MEMORY_CONFLICTED
            memory.tags = sorted(set(memory.tags + ["conflict"]))
            for other in conflicts:
                other.status = C.MEMORY_CONFLICTED
                other.tags = sorted(set(other.tags + ["conflict"]))
            audit.record(
                self.db,
                self.user.id,
                C.AUDIT_REMEMBER,
                f"Conflicting memory kept for {subject}",
                detail={
                    "new_memory": memory.id,
                    "conflicts_with": [m.id for m in conflicts],
                    "statement": content[:200],
                },
                severity="warning",
            )

        self.db.add(memory)
        self.db.flush()

        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_REMEMBER,
            f"Remembered ({layer}): {subject}",
            detail={
                "memory_id": memory.id,
                "confidence": confidence,
                "status": memory.status,
                "source_kind": source_kind,
                "source_id": source_id,
            },
        )
        return memory

    def _find_conflicts(self, kind: str, subject: str, content: str) -> list[Memory]:
        rows = list(
            self.db.scalars(
                select(Memory).where(
                    Memory.user_id == self.user.id,
                    Memory.kind == kind,
                    Memory.subject == subject[:255],
                    Memory.status.in_([C.MEMORY_CONFIRMED, C.MEMORY_INFERRED]),
                )
            )
        )
        return [row for row in rows if _statements_differ(row.content, content)]

    # ------------------------------------------------------------------
    def recall(
        self,
        query: str,
        *,
        limit: int = 8,
        layers: list[str] | None = None,
        min_score: float = 0.05,
    ) -> list[dict[str, Any]]:
        stmt = select(Memory).where(
            Memory.user_id == self.user.id,
            Memory.status != C.MEMORY_DELETED,
        )
        if layers:
            stmt = stmt.where(Memory.layer.in_(layers))

        query_terms = {t for t in query.lower().split() if len(t) > 2}
        query_vec = embed(query)
        scored: list[tuple[float, Memory]] = []

        for memory in self.db.scalars(stmt):
            haystack = f"{memory.subject} {memory.content} {memory.kind}".lower()
            keyword = sum(1 for term in query_terms if term in haystack) / max(len(query_terms), 1)
            semantic = 0.0
            if memory.embedding:
                semantic = cosine(query_vec, list(memory.embedding))
            score = 0.6 * keyword + 0.4 * max(0.0, semantic)
            if score >= min_score:
                scored.append((score, memory))

        scored.sort(key=lambda pair: -pair[0])
        return [
            {
                "memory": memory,
                "score": round(score, 3),
            }
            for score, memory in scored[:limit]
        ]

    # ------------------------------------------------------------------
    def correct(self, memory_id: str, *, content: str, note: str | None = None) -> Memory:
        memory = self.db.get(Memory, memory_id)
        if not memory or memory.user_id != self.user.id:
            raise ValueError("memory not found")

        previous = memory.content
        memory.content = content
        memory.status = C.MEMORY_CORRECTED
        memory.confidence = 1.0
        memory.last_verified_at = datetime.now(timezone.utc)
        memory.embedding = embed(f"{memory.subject} {content}")
        self.db.flush()

        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_LEARN,
            f"User corrected memory: {memory.subject}",
            detail={"memory_id": memory.id, "previous": previous[:300], "note": note},
            actor="user",
        )
        return memory

    def confirm(self, memory_id: str) -> Memory:
        memory = self.db.get(Memory, memory_id)
        if not memory or memory.user_id != self.user.id:
            raise ValueError("memory not found")
        memory.status = C.MEMORY_CONFIRMED
        memory.confidence = max(memory.confidence, 0.95)
        memory.last_verified_at = datetime.now(timezone.utc)
        self.db.flush()
        return memory

    def delete(self, memory_id: str) -> None:
        memory = self.db.get(Memory, memory_id)
        if not memory or memory.user_id != self.user.id:
            raise ValueError("memory not found")
        # Soft delete keeps the audit trail intact while removing the knowledge.
        memory.status = C.MEMORY_DELETED
        memory.content = "[deleted by user]"
        memory.embedding = None
        self.db.flush()
        audit.record(
            self.db,
            self.user.id,
            C.AUDIT_LEARN,
            f"User deleted memory: {memory.subject}",
            detail={"memory_id": memory.id, "layer": memory.layer},
            actor="user",
            severity="warning",
        )


def _statements_differ(a: str, b: str) -> bool:
    """Conservative: only flag genuinely different assertions.

    Punctuation must not matter ("updates." vs "updates,"), and a statement that
    only adds detail to another is a refinement rather than a contradiction.
    """

    def normalise(text: str) -> set[str]:
        return set(re.findall(r"[a-z0-9']+", text.lower()))

    a_terms, b_terms = normalise(a), normalise(b)
    if not a_terms or not b_terms:
        return False
    if a_terms == b_terms:
        return False
    # One statement strictly adds detail to the other: a refinement, not a clash.
    if a_terms <= b_terms or b_terms <= a_terms:
        return False
    jaccard = len(a_terms & b_terms) / len(a_terms | b_terms)
    return jaccard < 0.55
