"""Background worker.

Runs the loop that should not depend on a user clicking anything:
  * process the event inbox,
  * resume waiting / interrupted workflows,
  * mark commitments overdue.

Run once:      python -m app.worker --once
Run forever:   python -m app.worker --interval 15

This is a process, not a scheduler of its own. In production the same tick runs
under a queue consumer (or Temporal), and the database always holds the state.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core import constants as C
from app.core.config.settings import settings
from app.core.control import kill_switch_active
from app.db.models import Commitment, Integration, User, Workflow
from app.db.session import SessionLocal, create_schema
from app.integrations.base import ProviderError
from app.integrations.github_live import has_github_credentials, sync_github_activity
from app.integrations.google_live import sync_google_inbox
from app.integrations.slack_live import has_slack_credentials, sync_slack_messages
from app.observability import audit
from app.orchestrator import Orchestrator
from app.workflows.followup_nudge import MAX_NUDGES, NUDGE_COOLDOWN
from app.workflows.registry import FOLLOWUP_NUDGE, get_runtime

log = logging.getLogger("nightowl.worker")

STALE_RUNNING = timedelta(minutes=5)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def tick(db) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    summary = {
        "events": 0,
        "workflows_resumed": 0,
        "commitments_overdue": 0,
        "followups_triggered": 0,
    }

    for user in db.scalars(select(User)):
        if kill_switch_active(user, db):
            continue

        if settings.integration_mode == "live":
            gmail_conn = db.scalar(
                select(Integration).where(
                    Integration.user_id == user.id,
                    Integration.provider == "gmail",
                    Integration.mode == "live",
                    Integration.status == C.INTEGRATION_CONNECTED,
                )
            )
            if gmail_conn and gmail_conn.encrypted_refresh_token:
                try:
                    sync_google_inbox(db, user, max_results=10, process=False)
                except ProviderError as exc:
                    gmail_conn.status = C.INTEGRATION_DEGRADED
                    gmail_conn.health_note = str(exc)[:250]
                    db.commit()
                except Exception:
                    log.exception("live gmail sync failed for user %s", user.id)

            if has_slack_credentials(db, user.id):
                slack_conn = db.scalar(
                    select(Integration).where(
                        Integration.user_id == user.id,
                        Integration.provider == "slack",
                    )
                )
                if not slack_conn or slack_conn.health_note != "Disconnected by user.":
                    try:
                        sync_slack_messages(db, user, max_channels=10, limit_per_channel=15, process=False)
                    except ProviderError as exc:
                        if slack_conn:
                            slack_conn.status = C.INTEGRATION_DEGRADED
                            slack_conn.health_note = str(exc)[:250]
                            db.commit()
                    except Exception:
                        log.exception("live slack sync failed for user %s", user.id)

            if has_github_credentials(db, user.id):
                gh_conn = db.scalar(
                    select(Integration).where(
                        Integration.user_id == user.id,
                        Integration.provider == "github",
                    )
                )
                if not gh_conn or gh_conn.health_note != "Disconnected by user.":
                    try:
                        sync_github_activity(db, user, max_results=20, process=False)
                    except ProviderError as exc:
                        if gh_conn:
                            gh_conn.status = C.INTEGRATION_DEGRADED
                            gh_conn.health_note = str(exc)[:250]
                            db.commit()
                    except Exception:
                        log.exception("live github sync failed for user %s", user.id)

        results = Orchestrator(db, user).process_pending(limit=20)
        summary["events"] += len(results)

        runtime = get_runtime()

        # 1. Timed waits.
        for workflow in db.scalars(
            select(Workflow).where(
                Workflow.user_id == user.id, Workflow.status == C.WORKFLOW_WAITING
            )
        ):
            if kill_switch_active(user, db):
                break
            if workflow.waiting_until and _utc(workflow.waiting_until) <= now:
                runtime.run(db, workflow, user)
                summary["workflows_resumed"] += 1
                db.commit()

        # 2. Crash recovery: a workflow left `running` with a stale checkpoint.
        for workflow in db.scalars(
            select(Workflow).where(
                Workflow.user_id == user.id, Workflow.status == C.WORKFLOW_RUNNING
            )
        ):
            if kill_switch_active(user, db):
                break
            checkpoint = workflow.checkpoint_at or workflow.updated_at
            if checkpoint and _utc(checkpoint) < now - STALE_RUNNING:
                log.warning("resuming stale workflow %s", workflow.id)
                audit.record(
                    db,
                    user.id,
                    C.AUDIT_LEARN,
                    "Resumed interrupted workflow from its last checkpoint",
                    detail={"workflow_id": workflow.id, "step": workflow.current_step},
                    workflow_id=workflow.id,
                    severity="warning",
                )
                runtime.run(db, workflow, user)
                summary["workflows_resumed"] += 1
                db.commit()

        # 3. Commitments past their deadline.
        for commitment in db.scalars(
            select(Commitment).where(
                Commitment.user_id == user.id, Commitment.status == "pending"
            )
        ):
            if commitment.deadline and _utc(commitment.deadline) < now:
                commitment.status = "overdue"
                summary["commitments_overdue"] += 1
        db.commit()

        # 4. Trigger follow-up nudges for overdue/due commitments owed to the user.
        for commitment in db.scalars(
            select(Commitment).where(
                Commitment.user_id == user.id,
                Commitment.direction == C.COMMITMENT_OWED_TO_USER,
                Commitment.status.in_(["pending", "overdue"]),
            )
        ):
            if kill_switch_active(user, db):
                break
            due_for_nudge = commitment.status == "overdue" or (
                commitment.reminder_at is not None and _utc(commitment.reminder_at) <= now
            )
            if not due_for_nudge:
                continue
            if (commitment.nudge_count or 0) >= MAX_NUDGES:
                continue
            if commitment.last_nudged_at and _utc(commitment.last_nudged_at) > now - NUDGE_COOLDOWN:
                continue

            active_nudge = db.scalar(
                select(Workflow).where(
                    Workflow.user_id == user.id,
                    Workflow.kind == FOLLOWUP_NUDGE,
                    Workflow.correlation_id == f"nudge:{commitment.id}",
                    Workflow.status.in_(
                        [C.WORKFLOW_RUNNING, C.WORKFLOW_WAITING, C.WORKFLOW_AWAITING_APPROVAL]
                    ),
                )
            )
            if active_nudge:
                continue

            wf = runtime.start(
                db,
                user,
                kind=FOLLOWUP_NUDGE,
                event=None,
                seed={"commitment_id": commitment.id, "manual": False},
                correlation_id=f"nudge:{commitment.id}",
            )
            runtime.run(db, wf, user)
            summary["followups_triggered"] += 1
            db.commit()

    return summary


def run_tick_once() -> dict[str, int]:
    """Run one safe worker tick (email sync, orchestrator, workflow recovery, nudges)."""
    with SessionLocal() as db:
        try:
            summary = tick(db)
            if any(summary.values()):
                log.info("scheduled tick: %s", summary)
            return summary
        except Exception:
            log.exception("scheduled worker tick failed")
            return {}


async def run_email_scheduler(
    stop_event: asyncio.Event,
    *,
    interval_seconds: float | None = None,
) -> None:
    """Minimal stdlib async cron loop executing worker ticks without extra dependencies."""
    delay = (
        interval_seconds
        if interval_seconds is not None
        else max(60.0, float(settings.gmail_sync_interval_minutes) * 60.0)
    )
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            break
        except asyncio.TimeoutError:
            if stop_event.is_set():
                break
            await asyncio.to_thread(run_tick_once)


def main() -> None:
    parser = argparse.ArgumentParser(description="NightOwl worker")
    parser.add_argument("--once", action="store_true", help="run a single tick and exit")
    parser.add_argument(
        "--interval",
        type=int,
        default=max(1, settings.gmail_sync_interval_minutes) * 60,
        help="seconds between ticks (default: gmail_sync_interval_minutes * 60)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s :: %(message)s")
    create_schema()

    while True:
        run_tick_once()
        if args.once:
            return
        time.sleep(max(1, args.interval))


if __name__ == "__main__":
    main()
