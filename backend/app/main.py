"""FastAPI application.

Startup creates the schema and seeds the demo workspace if the database is empty,
so a fresh clone is immediately usable.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    activity,
    calendar,
    communications,
    control,
    integrations,
    memory,
    overview,
    simulate,
    work,
    workflows,
)
from app.core.config.settings import settings
from app.db.session import create_schema
from app.seed import seed_if_empty

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s :: %(message)s",
)
log = logging.getLogger("nightowl")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_schema()
    seed_if_empty()
    log.info(
        "NightOwl ready · db=%s · reasoning=%s · integrations=%s · runtime=%s",
        "postgres" if settings.is_postgres else "sqlite",
        settings.llm_provider,
        settings.integration_mode,
        settings.workflow_runtime,
    )
    yield


app = FastAPI(
    title="NightOwl",
    version="0.1.0",
    description=(
        "Your digital world, taken care of. Event-driven personal operations agent: "
        "context before action, permission before execution, verification before completion."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (
    overview,
    communications,
    calendar,
    work,
    memory,
    activity,
    control,
    integrations,
    simulate,
    workflows,
):
    app.include_router(module.router, prefix=settings.api_prefix)


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
        "database": "postgres" if settings.is_postgres else "sqlite",
        "reasoning_provider": settings.llm_provider,
        "integration_mode": settings.integration_mode,
        "workflow_runtime": settings.workflow_runtime,
        "kill_switch": settings.kill_switch,
    }


@app.get("/")
def root() -> dict[str, str]:
    return {
        "name": "NightOwl",
        "docs": "/docs",
        "health": "/api/health",
    }
