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
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core import constants as C
from app.db.models import Commitment, User, Workflow
from app.db.session import SessionLocal, create_schema
from app.observability import audit
from app.orchestrator import Orchestrator
from app.workflows.registry import get_runtime

log = logging.getLogger("nightowl.worker")

STALE_RUNNING = timedelta(minutes=5)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def tick(db) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    summary = {"events": 0, "workflows_resumed": 0, "commitments_overdue": 0}

    for user in db.scalars(select(User)):
        results = Orchestrator(db, user).process_pending(limit=10)
        summary["events"] += len(results)

        runtime = get_runtime()

        # 1. Timed waits.
        for workflow in db.scalars(
            select(Workflow).where(
                Workflow.user_id == user.id, Workflow.status == C.WORKFLOW_WAITING
            )
        ):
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

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="NightOwl worker")
    parser.add_argument("--once", action="store_true", help="run a single tick and exit")
    parser.add_argument("--interval", type=int, default=15, help="seconds between ticks")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s :: %(message)s")
    create_schema()

    while True:
        with SessionLocal() as db:
            try:
                summary = tick(db)
                if any(summary.values()):
                    log.info("tick: %s", summary)
            except Exception:
                log.exception("worker tick failed")
        if args.once:
            return
        time.sleep(max(1, args.interval))


if __name__ == "__main__":
    main()
