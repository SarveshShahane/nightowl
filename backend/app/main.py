"""FastAPI application.

Startup creates the schema and seeds the demo workspace if the database is empty,
so a fresh clone is immediately usable.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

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
from app.integrations.slack_live import run_slack_socket_mode
from app.seed import seed_if_empty
from app.worker import run_email_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s :: %(message)s",
)
log = logging.getLogger("nightowl")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_schema()
    seed_if_empty()
    reasoning_label = (
        f"{settings.llm_provider}:{settings.resolved_llm_model}"
        if settings.llm_enabled
        else f"{settings.llm_provider}(heuristic-fallback)"
        if settings.llm_provider != "heuristic"
        else "heuristic"
    )
    log.info(
        "NightOwl ready · db=%s · reasoning=%s · integrations=%s · runtime=%s · sync_cron=%sm",
        "postgres" if settings.is_postgres else "sqlite",
        reasoning_label,
        settings.integration_mode,
        settings.workflow_runtime,
        settings.gmail_sync_interval_minutes,
    )
    stop_event = asyncio.Event()
    scheduler_task: asyncio.Task[None] | None = None
    slack_socket_task: asyncio.Task[None] | None = None
    if settings.gmail_sync_interval_minutes > 0:
        scheduler_task = asyncio.create_task(run_email_scheduler(stop_event))
    if (
        settings.integration_mode == "live"
        and settings.slack_bot_token.strip()
        and settings.slack_app_token.strip()
    ):
        slack_socket_task = asyncio.create_task(run_slack_socket_mode(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        for task in (scheduler_task, slack_socket_task):
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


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
        "reasoning_model": settings.resolved_llm_model if settings.llm_enabled else "heuristic",
        "reasoning_enabled": settings.llm_enabled,
        "integration_mode": settings.integration_mode,
        "gmail_sync_interval_minutes": settings.gmail_sync_interval_minutes,
        "slack_socket_mode": bool(
            settings.integration_mode == "live"
            and settings.slack_bot_token.strip()
            and settings.slack_app_token.strip()
        ),
        "github_configured": bool(settings.github_token.strip()),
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
