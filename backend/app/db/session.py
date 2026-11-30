"""Database session + engine wiring.

Supports Postgres (production target) and SQLite (zero-infrastructure local
run and the default for tests).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config.settings import settings
from app.db.base import Base

_connect_args = (
    {"check_same_thread": False, "timeout": 30}
    if settings.database_url.startswith("sqlite")
    else {}
)

engine: Engine = create_engine(
    settings.database_url,
    echo=settings.sql_echo,
    pool_pre_ping=True,
    connect_args=_connect_args,
    future=True,
)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - dialect specific
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional unit of work. Commits on success, rolls back on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def create_schema() -> None:
    """Create extensions (Postgres) then all tables.

    For a production deployment, replace this with Alembic migrations; the
    extension bootstrap below is the one thing migrations cannot do for you.
    """
    if settings.database_url.startswith("postgresql"):
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    # Import models so they register on Base.metadata.
    from app.db import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _ensure_schema_columns()


def _ensure_schema_columns() -> None:
    """Safely add additive columns when booting against an existing local DB."""
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    is_pg = settings.is_postgres
    additive: list[tuple[str, str, str]] = [
        ("conversations", "thread_keys", "JSONB DEFAULT '[]'::jsonb" if is_pg else "JSON DEFAULT '[]'"),
        ("commitments", "last_nudged_at", "TIMESTAMPTZ" if is_pg else "DATETIME"),
        ("commitments", "nudge_count", "INTEGER DEFAULT 0" if is_pg else "INTEGER DEFAULT 0"),
        ("integrations", "sync_cursor", "VARCHAR(120)"),
    ]
    with engine.begin() as conn:
        for table, column, ddl in additive:
            if table not in table_names:
                continue
            existing = {col["name"] for col in inspector.get_columns(table)}
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
