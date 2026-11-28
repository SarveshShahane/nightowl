"""Shared pytest fixtures.

DATABASE_URL is set before the app package is imported, because the engine is
created from settings at import time. Tests use SQLite so the suite runs with no
external services; the same schema is used on Postgres with pgvector.
"""

from __future__ import annotations

import os
import pathlib

os.environ["DATABASE_URL"] = "sqlite:///./test_nightowl.db"
os.environ["LLM_PROVIDER"] = "heuristic"
os.environ["AUTONOMY_CEILING"] = "conditional"
os.environ["INTEGRATION_MODE"] = "mock"

import pytest
from sqlalchemy import delete

from app.db.base import Base
from app.db.session import SessionLocal, create_schema, engine
from app.seed import seed

TEST_DB = pathlib.Path("test_nightowl.db")


@pytest.fixture(scope="session", autouse=True)
def _schema():
    create_schema()
    yield
    engine.dispose()
    if TEST_DB.exists():
        TEST_DB.unlink()


@pytest.fixture()
def db():
    """A clean database for every test."""
    from app.core.config.settings import settings
    from app.integrations.mock import MockProviderState

    settings.kill_switch = False
    MockProviderState.clear_all()

    with SessionLocal() as session:
        for table in reversed(Base.metadata.sorted_tables):
            session.execute(delete(table))
        session.commit()
        yield session
        session.rollback()


@pytest.fixture()
def user(db):
    return seed(db)


@pytest.fixture()
def open_policies(user, db):
    """Policies that let the agent act without approval — used to test execution."""
    user.policies = {
        **user.policies,
        "respect_quiet_hours": False,
        "focus_blocks": [],
        "autonomous_scheduling": True,
        "autonomous_routine_acknowledgements": True,
    }
    db.commit()
    return user
