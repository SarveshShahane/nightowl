"""Memory: evidence, conflict preservation, correction and deletion."""

from __future__ import annotations

from app.core import constants as C
from app.db.models import AuditLog, Memory
from app.intelligence.memory import MemoryService
from sqlalchemy import select


def test_conflicting_statements_are_both_kept(user, db):
    service = MemoryService(db, user)
    first = service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="project_deadline",
        subject="Lumen deadline",
        content="The dataset arrives on November 22.",
        confidence=0.9,
        status=C.MEMORY_CONFIRMED,
        source_kind="message",
    )
    second = service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="project_deadline",
        subject="Lumen deadline",
        content="The dataset moved to December 5 after privacy review.",
        confidence=0.7,
        source_kind="message",
    )
    db.commit()

    db.refresh(first)
    assert second.status == C.MEMORY_CONFLICTED
    assert first.status == C.MEMORY_CONFLICTED
    assert db.scalar(select(Memory).where(Memory.id == first.id)) is not None
    assert "conflict" in second.tags


def test_refinement_is_not_a_conflict(user, db):
    service = MemoryService(db, user)
    service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="person_preference",
        subject="Priya",
        content="Prefers written updates.",
        confidence=0.8,
        status=C.MEMORY_CONFIRMED,
    )
    refined = service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="person_preference",
        subject="Priya",
        content="Prefers written updates, sent on Friday mornings.",
        confidence=0.9,
        status=C.MEMORY_CONFIRMED,
    )
    db.commit()
    assert refined.status == C.MEMORY_CONFIRMED


def test_correction_and_deletion_are_audited(user, db):
    service = MemoryService(db, user)
    memory = service.write(
        layer=C.MEMORY_PROCEDURAL,
        kind="scheduling_preference",
        subject="Meeting window",
        content="Never before 9am.",
        confidence=0.9,
        status=C.MEMORY_CONFIRMED,
    )
    db.commit()

    corrected = service.correct(memory.id, content="Never before 10am on Mondays.", note="user fix")
    assert corrected.status == C.MEMORY_CORRECTED
    assert corrected.confidence == 1.0

    service.delete(memory.id)
    db.commit()
    assert db.get(Memory, memory.id).status == C.MEMORY_DELETED

    learn_entries = list(
        db.scalars(select(AuditLog).where(AuditLog.category == C.AUDIT_LEARN))
    )
    assert any("corrected memory" in entry.summary for entry in learn_entries)
    assert any("deleted memory" in entry.summary for entry in learn_entries)


def test_recall_ranks_relevant_memories(user, db):
    service = MemoryService(db, user)
    service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="project_fact",
        subject="Lumen Labs integration",
        content="Lumen requires short-lived tokens with refresh rotation.",
        confidence=0.9,
        status=C.MEMORY_CONFIRMED,
    )
    service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="person_preference",
        subject="Coffee",
        content="Prefers oat milk flat white.",
        confidence=0.6,
    )
    db.commit()

    results = service.recall("token rotation for the Lumen integration", limit=2)
    assert results
    assert results[0]["memory"].subject == "Lumen Labs integration"


def test_deleted_memory_is_not_recalled(user, db):
    service = MemoryService(db, user)
    memory = service.write(
        layer=C.MEMORY_SEMANTIC,
        kind="fact",
        subject="Secret",
        content="Something temporary about tokens.",
        confidence=0.5,
    )
    db.commit()
    service.delete(memory.id)
    db.commit()

    results = service.recall("tokens", limit=5)
    assert all(item["memory"].id != memory.id for item in results)
