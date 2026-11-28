# Workflow Execution

## Guarantees

1. **Durable.** State is in the database, not in a process. A crash loses at most
   the current step's in-memory work.
2. **Resumable.** Execution restarts at the first step whose status is `pending`.
3. **Idempotent.** Handlers read their own prior output and skip completed work;
   every external effect carries a unique idempotency key.
4. **Bounded.** `WORKFLOW_MAX_STEPS` caps total steps; actions cap attempts. Loops
   are impossible by construction.
5. **Stoppable.** The kill switch is checked before every step and again inside the
   execution engine.

## State

```json
{
  "kind": "meeting_lifecycle",
  "status": "awaiting_approval",
  "current_step": "prepare_event_action",
  "steps": [
    {"name": "gather_context", "status": "done", "attempts": 1, "note": "context: 4 tasks"},
    {"name": "choose_time", "status": "done", "attempts": 1, "note": "chosen 2026-12-09T19:00Z"},
    {"name": "prepare_event_action", "status": "pending", "attempts": 1, "note": "needs approval"}
  ],
  "context": {"analysis": {}, "brief": {}, "chosen_slot": {}, "event_action_id": "..."},
  "checkpoint_at": "2026-11-24T09:21:04Z"
}
```

`context` is the only channel between steps, and it is JSON. That forces the
serializable-payload discipline that makes resumption across processes possible.

## Step contract

```python
def handler(ctx: StepContext) -> StepOutcome
```

`StepOutcome.status` is one of:

| Status | Runtime behaviour |
| --- | --- |
| `continue` | Mark done, run the next step |
| `done` | Mark done, complete the workflow early |
| `blocked` | Park as `awaiting_approval`, leave the step pending |
| `waiting` | Park as `waiting` with `waiting_until` |
| `failed` | Mark failed, stop, audit |

## Meeting lifecycle

| Step | Responsibility | Notes |
| --- | --- | --- |
| `gather_context` | Project, person, open tasks, commitments, decisions, recalled memories | Produces the brief used everywhere after |
| `choose_time` | Candidate slots, scoring, chosen slot, negotiation flag | Requests without a concrete time are always flagged |
| `prepare_event_action` | Policy-evaluated proposal for `create_calendar_event` | Parks if approval is required |
| `execute_event_action` | Execute + create/update the meeting row | Idempotency key is derived from the workflow id |
| `verify_event` | Re-read provider state, compare fields | Failure escalates rather than claiming success |
| `prepare_briefing` | Objective, agenda, open items, prior decisions | Runs before the email gate so the user is prepared either way |
| `send_confirmation` | Compose + policy gate + execute + verify | A failed courtesy email does not invalidate the meeting |
| `record_followups` | Prep task, episodic memory, conversation state | Marks the loop closed |

## Resume paths

* **Approval granted** → `POST /api/approvals/{id}/decide` executes the action and
  calls `runtime.run`, which finds the first pending step.
* **Timer elapsed** → worker tick resumes `waiting` workflows.
* **Crash** → worker tick resumes `running` workflows whose checkpoint is older
  than five minutes.
* **Manual** → `POST /api/workflows/{id}/run`.

## Swapping in Temporal

The runtime interface is:

```python
class WorkflowRuntime(Protocol):
    def start(db, user, *, kind, event, seed, correlation_id) -> Workflow: ...
    def run(db, workflow, user, *, max_steps=None) -> Workflow: ...
```

A Temporal adapter maps each step to an activity and keeps `context` in workflow
state. The step handlers are already pure enough (inputs from `context`, effects
through the execution engine) to move without rewriting the definitions. The
database runtime stays the default for local development because it needs no extra
service and its failure modes are easy to reason about.

## Deliberate non-feature: no agentic loops

A step may not decide to plan new steps at runtime. Plans are declared, ordered and
reviewable. That is what makes "why did it do that?" answerable from the `steps`
array alone.
