# NightOwl

**Your digital world, taken care of.**

NightOwl is a personal operations agent: it reads what happens across your email,
calendar and team tools, understands what it means, remembers commitments, and
takes a small number of carefully verified actions on your behalf — or asks you
first.

This repository is the **foundation** described in the product blueprint: the
event model, memory model, policy engine, durable workflow runtime and verified
execution, plus a working dashboard and one complete end-to-end workflow
(the intelligent meeting lifecycle).

> Status: **Phase 0–1 foundation, runnable end to end.** 37 backend tests pass.
> Providers are simulated locally (no OAuth keys required) and reasoning runs on a
> deterministic provider by default, so the whole loop works offline.

---

## What actually works

| Area | Implemented |
| --- | --- |
| Event ingestion | Normalized event contract, deterministic idempotency keys, crash-safe inbox with claim/lease, duplicate suppression |
| Untrusted content | Prompt-injection scanner, quarantine, audit trail, envelope framing for model calls |
| Understanding | Intent, urgency, meeting signals, temporal parsing ("before Friday… meet Wednesday" → Wednesday), commitment + task extraction, evidence and confidence on every field |
| Context | Cross-platform people/project/conversation reconstruction, project briefs, memory recall |
| Memory | Four layers (episodic/semantic/procedural/prospective), source attribution, confidence, conflict preservation, user correction and deletion, keyword + vector recall |
| Policy | Deterministic risk derivation, autonomy levels, protected/blocked recipients, quiet hours, focus-time protection, daily autonomous budget, ambiguity gates |
| Execution | Full action lifecycle, approval records, idempotency keys, reconcile-before-retry, verification by re-reading provider state, bounded retries, escalation |
| Workflows | Durable database-backed runtime, per-step checkpoints, resumable after approval or crash, kill switch, loop protection |
| Meeting lifecycle | Context → slot scoring → policy gate → event created → verified → briefing → confirmation email → follow-up task |
| Dashboard | Overview, Communications, Calendar, Tasks & Commitments, Memory, Activity & Control |
| Safety UX | Approval queue with plain-language policy reasons, kill switch, policy toggles, action ledger with verification method, append-only audit log |

### Deliberately simulated for now

* **Integrations** are in-database simulators (`gmail`, `google_calendar`, `slack`,
  `github`) that commit independently and can inject timeouts, rate limits or
  rejections. Provider state is real enough to verify against, and the adapters
  are the only place provider details live — swapping in live OAuth clients is a
  registry change plus credentials.
* **Reasoning** defaults to a deterministic heuristic provider. `LLM_PROVIDER=openai`
  switches to any OpenAI-compatible endpoint with structured output, a per-workflow
  call budget, and automatic fallback to the heuristic result.
* **Auth** is single-user/local. Every query is already scoped by `user_id`.
* **Temporal** is not wired; the runtime interface is documented and the built-in
  runtime is durable instead (see `docs/architecture/workflow-execution.md`).

---

## Quickstart

### 1. Infrastructure (optional but recommended)

```bash
cd infrastructure
cp .env.example ../backend/.env     # then edit if you like
docker compose up -d                # Postgres + pgvector, Redis
```

Postgres is the production path. **You can skip Docker entirely** — the app falls
back to SQLite, where vector search degrades to in-process cosine similarity:

```bash
export DATABASE_URL=sqlite:///./nightowl.db
```

### 2. Backend

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m app.seed                  # creates the demo workspace
uvicorn app.main:app --reload       # http://127.0.0.1:8000  (docs at /docs)
```

The app also seeds itself on first boot if the database is empty.

### 3. Frontend

```bash
cd frontend
npm install
npm run dev                         # http://localhost:5173 (proxies /api to :8000)
```

### 4. Worker (separate process)

```bash
cd backend
python -m app.worker --once         # one tick
python -m app.worker --interval 15  # continuous: inbox, resumes, overdue commitments
```

### Make targets

```bash
make install   # backend + frontend dependencies
make api       # uvicorn on :8000
make web       # vite on :5173
make worker    # worker loop
make test      # pytest
make build     # type-check + production frontend build
```

---

## Five-minute demo

1. Open the dashboard. **Overview** shows priority attention (an overdue dependency,
   a blocked task, a promise you made) with the evidence behind each.
2. Click **Simulate event → "Meeting request (complete lifecycle)"**.
   NightOwl ingests it, reconstructs context, scores slots and — because the time
   came from an ambiguous phrase or needs approval — parks the workflow in
   **Activity & Control → Waiting for you** with reasons in plain language.
3. **Approve**. Watch the workflow resume from its checkpoint: event created,
   verified against provider state, briefing written, confirmation email sent,
   follow-up task created.
4. Open **Calendar** and expand the new meeting: objective, agenda, open items,
   prior decisions from memory.
5. Try **"Prompt injection attempt"**: the event is quarantined, nothing is
   proposed, and a critical entry appears under **Security** in the audit log.
6. Flip the **kill switch**. Queued actions are cancelled, running workflows park,
   approvals are refused until you release it.

Everything you just did is in the audit trail with its policy reason codes.

---

## Architecture at a glance

```
 UI (React + TS + Tailwind)
        │  /api
        ▼
 FastAPI ── policy engine (pure, deterministic)
   │   └── orchestrator (observe → understand → remember → anticipate)
   │           └── workflows (durable, checkpointed)
   │                   └── execution engine (idempotency → verify → reconcile)
   │                           └── integration adapters ──► provider state
   ├── SQLAlchemy / Postgres + pgvector (SQLite for local)
   └── append-only audit log
```

Full detail: [`docs/architecture/system-architecture.md`](docs/architecture/system-architecture.md)

---

## Repository layout

```
nightowl/
├── backend/
│   ├── app/
│   │   ├── api/            # HTTP surface (overview, comms, calendar, work, memory, activity, control, integrations, simulate, workflows)
│   │   ├── core/           # config, constants, policy engine, control, security (guard, crypto, isolation)
│   │   ├── db/             # declarative models, session, schema bootstrap
│   │   ├── events/         # normalize + ingest (idempotent, guarded inbox)
│   │   ├── context/        # people/projects/conversations, availability
│   │   ├── intelligence/   # provider abstraction, heuristic understanding, temporal, scheduling, memory, prioritization
│   │   ├── workflows/      # runtime + meeting lifecycle + registry
│   │   ├── execution/      # action engine, verification
│   │   ├── integrations/   # adapter contract, provider adapters, mock transport
│   │   ├── observability/  # audit
│   │   ├── orchestrator.py # the central loop
│   │   ├── seed.py         # demo workspace
│   │   └── worker.py       # inbox / resume / overdue tick
│   └── tests/              # 37 tests: policy, temporal, scheduling, memory, execution, lifecycle
├── frontend/src/
│   ├── components/         # shell, UI primitives, simulate drawer
│   ├── features/           # six dashboard areas
│   ├── services/api.ts     # typed client
│   └── lib/                # formatting + data hook
├── workflow_workers/       # how to deploy the worker separately
├── infrastructure/         # docker-compose, env template, Dockerfile
└── docs/                   # product, architecture, security, decisions, api
```

---

## Configuration

Copy `infrastructure/.env.example` to `backend/.env`. The ones that matter:

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///./nightowl.db` | Postgres + pgvector in production |
| `LLM_PROVIDER` | `heuristic` | `openai` for a real model; falls back on any failure |
| `LLM_API_KEY` | — | Never commit; server-side only |
| `AUTONOMY_CEILING` | `conditional` | Global maximum; policies can only narrow it |
| `REQUIRE_APPROVAL_FOR_HIGH_RISK` | `true` | Non-negotiable safety default |
| `INTEGRATION_MODE` | `mock` | `live` once OAuth credentials exist |
| `WORKFLOW_RUNTIME` | `db` | `temporal` target documented, not wired |
| `KILL_SWITCH` | `false` | Env default; the durable switch lives on the user record |

---

## API surface

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/overview` | Stats, attention, activity, upcoming, controls |
| GET | `/api/conversations`, `/api/events` | Communication intelligence |
| GET | `/api/calendar` | Meetings, busy blocks, scored slots |
| GET/PATCH | `/api/tasks`, `/api/commitments` | Work and promises |
| GET/POST/DELETE | `/api/memory` | Inspect, correct, confirm, forget |
| GET | `/api/activity`, `/api/actions`, `/api/workflows` | Audit and execution |
| GET/POST | `/api/approvals` | Human decisions |
| GET/PUT | `/api/policies` | Autonomy configuration |
| POST | `/api/control/kill-switch` | Stop/resume execution |
| POST | `/api/simulate` | Run an event through the full loop |

Full request/response notes: [`docs/api/README.md`](docs/api/README.md)

---

## Tests

```bash
cd backend && pytest -q      # 37 passed
cd frontend && npm run build # tsc + vite
```

The suite covers: policy precedence and every deny/escalate rule, temporal
parsing regressions, scheduling constraints (focus time, attendee time zones,
requested-day preference), memory conflict preservation and correction, the action
lifecycle including timeout-reconcile and replay, kill switch, injection
quarantine, duplicate delivery, and the end-to-end meeting lifecycle.

---

## Engineering principles enforced in code

* **Context before action** — workflows start from a reconstructed brief, not a message.
* **Permission before execution** — the LLM proposes; `app/core/policies/engine.py` decides.
* **Evidence before memory** — writes require a source and a confidence.
* **Verification before completion** — actions succeed only after provider state is re-read.
* **Recovery before retry** — a timeout triggers reconciliation, not a second call.
* **Deterministic control around probabilistic intelligence** — scheduling, policy, idempotency and state machines are ordinary code.
* **Human control always** — approvals, correction, deletion, kill switch, full audit.

---

## Roadmap mapping

| Phase | Blueprint | Here |
| --- | --- | --- |
| 0 | Foundation | ✅ schema, contracts, policy, audit, tests |
| 1 | Communication + scheduling | ✅ Gmail/Calendar adapters (simulated), meeting lifecycle |
| 2 | Memory + commitments | ✅ structured memory, conflicts, commitment tracking |
| 3 | Proactive workflows | ◐ deadline risk, blockers, follow-up tasks, worker tick |
| 4 | Autonomous communication | ◐ approval gates + conditional sends, negotiation email |
| 5 | Multi-platform | ◐ Slack/GitHub adapters present; cross-platform linking is basic |
| 6 | Production hardening | ◐ local only: no OAuth, no Alembic, no Temporal, no multi-tenant auth |

### Honest limitations

* Live OAuth flows, token refresh and webhook subscriptions are not implemented;
  the adapters are structured for them.
* Embeddings are hashed bag-of-words, not a trained model. The pgvector column and
  recall path are real; swap `embed()` for a model to get semantic quality.
* Approval is a single user role; there is no delegated-approver model.
* `SQLite` is for development only. Postgres migrations should replace
  `create_schema()` via Alembic before production.

See [`docs/decisions/`](docs/decisions) for the reasoning behind these trade-offs.
