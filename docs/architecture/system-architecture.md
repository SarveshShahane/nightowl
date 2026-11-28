# System Architecture

## Shape

A **modular monolith with a durable worker** — one deployable API, one worker, one
database. Boundaries are enforced by package structure and by a single rule: only
the execution engine may cause an external effect.

```
             ┌──────────────────────────── UI (React/TS) ────────────────────────────┐
             │ Overview · Communications · Calendar · Tasks · Memory · Control      │
             └───────────────────────────────┬──────────────────────────────────────┘
                                             │ /api (typed JSON)
┌────────────────────────────────────────────▼──────────────────────────────────────┐
│ FastAPI                                                                           │
│  api/*  ── read models, commands, human decisions                                 │
└───────────────┬───────────────────────────────────────────────────────────────────┘
                │
┌───────────────▼───────────────┐   ┌──────────────────────────────────────────────┐
│ Orchestrator                  │   │ Policy engine (pure functions)               │
│ observe → understand →        │──▶│ risk · autonomy · ceiling · recipient rules  │
│ remember → anticipate         │   │ quiet hours · focus · budget · ambiguity     │
└───────┬───────────────┬───────┘   └──────────────────────────────────────────────┘
        │               │
        │               ▼
        │      ┌────────────────────────────────────────────┐
        │      │ Durable workflow runtime                   │
        │      │ steps · checkpoints · resume · kill switch │
        │      └───────────────────┬────────────────────────┘
        │                          │
        ▼                          ▼
┌───────────────────┐   ┌────────────────────────────────────────────────────────┐
│ Event inbox       │   │ Execution engine                                       │
│ normalize · guard │   │ idempotency → execute → verify → reconcile → escalate   │
│ dedupe · lease    │   └───────────────────┬────────────────────────────────────┘
└───────────────────┘                       │
                                            ▼
                              ┌──────────────────────────────────┐
                              │ Integration adapters             │
                              │ gmail · calendar · slack · github│
                              └──────────────┬───────────────────┘
                                             ▼
                              provider state (mock simulator today)

Storage: PostgreSQL + pgvector (SQLite locally) · append-only audit · Redis (cache/limits, optional)
```

## Layers and responsibilities

### 1. Integration adapters (`app/integrations`)

Own authentication, payload shapes, capability declarations, rate limits and
error semantics. The intelligence layer speaks capabilities (`create_calendar_event`),
never provider vocabulary. Three error classes carry meaning downstream:

* `ProviderTimeout` — response lost, effect **may** have been applied. Ambiguous.
* `ProviderRateLimited` — retryable with backoff.
* `ProviderRejected` — definitive, no effect. Fail without retry.

The local transport commits in its own session, so "the provider applied it but we
lost the response" is a real, testable condition rather than a mock that lies.

### 2. Events (`app/events`)

One normalized shape for every source: id, source, type, external id, actor,
timestamp, text/subject, recipients, thread key, raw payload.

Ingestion is the only write path into the system and does exactly three things:
build a deterministic idempotency key, scan untrusted text, and put a row in the
inbox. Interpretation happens later, so an ingestion bug cannot cause an action.

The inbox implements a lease: `processing` rows carry `claimed_at` and are
reclaimable after five minutes, so a crashed worker does not lose work.

### 3. Context (`app/context`)

Resolves people (by email handle), projects (name + description keywords),
conversations (thread key, then normalized subject + participant) and availability
(meetings plus focus blocks, converted from local time to UTC).

### 4. Intelligence (`app/intelligence`)

* `provider.py` — one interface, two implementations, hard call budget, fallback.
* `heuristic.py` — deterministic classification and extraction with evidence.
* `temporal.py` — weekday/time parsing, including choosing the weekday that is
  being *proposed* over one mentioned as a deadline.
* `scheduling.py` — candidate generation and scoring; focus time down-ranks,
  only real meetings veto, attendee time zones constrain, requested day wins.
* `memory.py` — structured memory with conflict preservation.
* `prioritization.py` — attention scoring with evidence and suggested next step.

### 5. Policy (`app/core/policies`)

Pure and synchronous, evaluated twice: at proposal and again at execution.
Precedence: kill switch → hard denies → protected people → high risk → autonomy
mapping → ceiling → context rules. Every verdict carries reason codes that the UI
renders in plain language.

### 6. Workflows (`app/workflows`)

Definitions are ordered steps with pure-ish handlers. State lives in the database:
`steps[]` (name, status, note, attempts) and `context` (JSON) are committed after
every step. Handlers are idempotent and read their own prior output, so a resume
never repeats an external effect.

### 7. Execution (`app/execution`)

The only code that may call an adapter. Lifecycle:
`proposed → validated → awaiting_approval → executing → verifying → succeeded`,
with `recovering`, `failed`, `escalated`, `cancelled`, `rejected` branches.
Before the call the attempt is committed; after the call the effect is verified by
reading provider state. Timeout → reconcile first, retry only if the effect is
absent. Bounded attempts, then escalation.

### 8. Observability (`app/observability`)

Append-only audit with categories mirroring the loop (`observe`, `understand`,
`remember`, `anticipate`, `decide`, `execute`, `verify`, `learn`, `policy`,
`security`). Never updated, never deleted.

## Data flow: one meeting request

1. Webhook/simulation → `ingest` → normalized event, guard scan, idempotency key.
2. Orchestrator claims it, resolves person/project/conversation, records a message.
3. Reasoning produces intent + meeting signal + commitments, all with evidence.
4. Commitments, tasks, decisions and memories are persisted with sources.
5. Meeting intent → `meeting_lifecycle` workflow, seeded with the analysis.
6. Steps: gather context → score slots → propose event (policy) → execute → verify
   → briefing → confirmation email (its own policy gate) → follow-up task.
7. Blocked steps park the workflow in `awaiting_approval`; the approval endpoint
   resumes it from the checkpoint.
8. Every transition writes an audit entry.

## Why not microservices, Kafka or multi-agent

The failure modes that matter here are reasoning errors and unsafe actions, not
throughput. A single process with strong internal boundaries keeps policy,
verification and state in one transaction. Services are extracted when load or
ownership demands it, not pre-emptively. Multiple autonomous agents are avoided
because cross-agent disagreement is much harder to audit than one orchestrator
with specialised modules.
