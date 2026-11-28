# ADR 0002 — Reconcile before retry, verify before completion

**Status:** accepted · **Date:** 2026-11-24

## Context

Autonomous systems fail most dangerously in the ambiguous middle: a request timed
out. Did the calendar event get created? The naive options are both wrong — retrying
creates duplicates, and not retrying loses the action.

## Decision

Every external action has three properties:

1. A **unique idempotency key** stored with the action and passed to the provider.
2. A **verification step** that re-reads provider state and compares it with the
   intended effect.
3. A **reconciliation branch**: on timeout, verify first. Only retry when the effect
   is absent.

An action is `succeeded` only after verification passes. A provider 200 is not
evidence.

## Implementation

* `ExternalRecord.idempotency_key` is unique, so a duplicate insert is impossible
  even if two attempts race.
* `ExecutionEngine.execute` commits the attempt *before* calling the provider, so a
  crash leaves a reconcilable record.
* `ProviderTimeout` never increments a "failure" counter directly; it routes through
  `_reconcile()`.
* The mock transport can inject `timeout_after_commit` (effect applied, response
  lost) and `timeout_before_commit` (nothing applied) — both are covered by tests.

## Consequences

* Slightly more code per action, and every adapter must support `read`.
* Some providers cannot confirm final delivery (e.g. email). In those cases the
  recorded status is deliberately narrower: "accepted by provider", not "delivered".
* Verification itself can be ambiguous. If the effect is present but fields differ,
  the action becomes `recovering` and is escalated rather than retried.
