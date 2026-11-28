# Data Model

The schema models a person's digital life, not Gmail's or Slack's shape. Defined in
`backend/app/db/models.py`.

## Entities

| Entity | Purpose | Key invariant |
| --- | --- | --- |
| `User` | Account owner, timezone, working hours, policies | Policies are data, evaluated by code |
| `Integration` | Connected platform, scopes, health | Refresh token encrypted at rest; never serialized |
| `Person` | Contact across platforms | Emails + handles; one row per human |
| `Project` | Shared context for related activity | Optional deadline and sensitivity |
| `Conversation` | Thread across sources | `sources[]` records every platform it spans |
| `Message` | Communication content + understanding | Unique `(user, source, external_id)` |
| `Event` | Normalized inbound activity | Unique idempotency key; lease fields |
| `Decision` | Proposed or confirmed decision | Linked to project and source message |
| `Commitment` | Promise with a direction and deadline | `user_owes` / `owed_to_user`, confidence, evidence |
| `Task` | Work to be completed | `blocked_by[]` for dependencies |
| `Meeting` | Calendar event + context | Verification state, briefing |
| `Memory` | Persisted knowledge | Layer, status, source, confidence, embedding |
| `Workflow` | Durable multi-step execution | `steps[]` + `context` checkpointed |
| `Action` | One external effect | Unique idempotency key, policy reasons, verification |
| `Approval` | Human authorization | One row per gate; decision immutable |
| `AuditLog` | Trace of everything | Append-only |
| `ExternalRecord` | Provider state (local simulator) | Unique `(provider, kind, external_id)` and idempotency key |
| `ProviderFault` | Deterministic fault injection | Consumed once per injected failure |

## Why these choices

**Idempotency is a database constraint.** `Event`, `Action` and `ExternalRecord`
each carry a unique idempotency key. A retry, a replayed webhook or a resumed
workflow cannot create a second effect, because the second insert fails.

**Effort kept near the truth.** `Event.payload` stores normalized text plus the raw
provider payload, so a future parser change can reprocess history without
re-fetching from the provider.

**Evidence is a column, not a convention.** `Memory`, `Commitment`, `Task` and
`Decision` all carry `source_kind` + `source_id` + `confidence`. Nothing can enter
memory without them.

**Conflicts are first class.** `Memory.status` includes `conflicted`. When two
sources disagree, both rows persist, both are tagged, and the UI surfaces the
disagreement for a human to resolve. There is no "last write wins" path.

**Approvals are separate rows from actions.** An approval records who authorized
what, when, with an optional note, independently of whether the action then
succeeded. This survives a restart and is auditable on its own.

**Vector storage degrades gracefully.** `EmbeddingType` emits `vector(384)` on
Postgres (pgvector) and `JSON` on SQLite. Recall combines keyword overlap with
cosine similarity, so behaviour is consistent across both, with one path using an
index in production.

## Relationships (logical)

```
User 1─* Integration
User 1─* Person ──* Conversation      (participants)
User 1─* Project ──* Conversation
Conversation 1─* Message ──1 Event
Event 1─* Memory, Commitment, Task, Decision     (via source_kind/source_id)
Project 1─* Task, Commitment, Meeting, Decision
Commitment 1─1 Task (optional)
Meeting 1─* Memory (episodic)
Workflow 1─* Action 1─1 Approval
Action 1─1 ExternalRecord (by idempotency key)
```

## Indexes that matter

* `events (user_id, processing_status)` — inbox claim.
* `commitments (user_id, status)` — attention queries.
* `audit_logs (user_id, at)` — activity feed.
* Unique `actions.idempotency_key`, `external_records.idempotency_key`.
* pgvector index on `memories.embedding` (add in production migrations).

## Migration path

`create_schema()` creates the `vector` extension and all tables for local
development. Before production: introduce Alembic, generate an initial revision
from these models, and add an HNSW or IVFFlat index on `memories.embedding`.
