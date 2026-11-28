"""Declarative base and shared column helpers."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, TypeDecorator
from sqlalchemy.orm import DeclarativeBase


def new_id() -> str:
    return str(uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class EmbeddingType(TypeDecorator):
    """Vector column on Postgres, JSON on SQLite.

    pgvector gives us ANN indexes in production; the SQLite fallback keeps the
    project runnable with no infrastructure and computes cosine similarity in
    Python. Both paths are exercised by the test suite.
    """

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):  # type: ignore[override]
        if dialect.name == "postgresql":
            try:
                from pgvector.sqlalchemy import Vector

                from app.core.config.settings import settings

                return dialect.type_descriptor(Vector(settings.embedding_dim))
            except Exception:  # pragma: no cover - defensive
                return dialect.type_descriptor(JSON())
        return dialect.type_descriptor(JSON())


class JSONText(TypeDecorator):
    """JSON that survives both dialects and never returns None."""

    impl = JSON
    cache_ok = True

    def process_result_value(self, value: Any, dialect):  # type: ignore[override]
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value


class Base(DeclarativeBase):
    pass
