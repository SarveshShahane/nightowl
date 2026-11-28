# ADR 0001 — Modular monolith with a durable database runtime

**Status:** accepted · **Date:** 2026-11-24

## Context

NightOwl needs durable multi-step execution: a workflow may start at 23:00, wait for
a reply, check again at 08:00, request approval, then finish. It also needs strict
policy enforcement and one place that owns external effects.

The blueprint suggested Temporal, and the shape it implies (durable state, timers,
retries) is correct. The question was whether to make it a hard dependency on day
one of a solo-project foundation.

## Decision

Start with a modular monolith plus a database-backed workflow runtime. Define a
`WorkflowRuntime` protocol so Temporal can be adopted without touching workflow
definitions.

## Why

* **Zero extra services for local development.** A reviewer can clone, install and
  see the full loop without running Postgres, Redis and a Temporal cluster.
* **The hard part is the state machine, not the scheduler.** Checkpoints,
  idempotency keys, verification and kill-switch semantics are implemented and
  tested here; they port unchanged.
* **Debuggability.** A workflow's state is one queryable row, and its audit trail is
  next to it.
* **Honest failure modes.** With SQLite and a single process, "the worker crashed
  mid-step" is trivially reproducible.

## Consequences

* Postgres is required for anything real (concurrency, pgvector indexes). SQLite is
  development only.
* Timers are polling-based (worker tick), not exact. Fine at this scale.
* Temporal remains the right answer for cross-region durability, long timers,
  visibility tooling and high fan-out. The migration is expected, and the step
  handlers were written to make it mechanical.

## Rejected alternatives

* **Celery/RQ** — a task queue is not a workflow engine; retries and state would
  have to be rebuilt anyway.
* **Microservices per domain** — distributed transactions for no load reason.
* **Multi-agent framework** — harder to audit, and the failure mode we care about
  is unauthorised action, which needs a single policy chokepoint.
