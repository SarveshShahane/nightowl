# API Reference

Base path: `/api`. All responses are JSON. The single local user is resolved per
request and every query is scoped to that user.

Interactive docs: `http://127.0.0.1:8000/docs`.

## Overview

`GET /overview`

```json
{
  "greeting": "Good morning",
  "name": "Avery",
  "stats": {
    "messages_processed": 4,
    "meetings_scheduled": 3,
    "tasks_identified": 6,
    "pending_commitments": 3,
    "needs_attention": 4
  },
  "attention": [
    {
      "id": "…",
      "kind": "commitment_at_risk",
      "severity": "critical",
      "title": "Waiting on Dana: Lumen Labs event dataset",
      "detail": "…",
      "evidence": ["Commitment recorded Nov 22 (confidence 93%)", "Deadline: Sun Nov 22"],
      "suggested_action": "Prepare a follow-up message",
      "href": "/tasks",
      "score": 95
    }
  ],
  "recent_activity": [],
  "upcoming_meetings": [],
  "commitments": [],
  "workflows": [],
  "controls": {
    "autonomous_execution": true,
    "kill_switch": false,
    "pending_approvals": 1,
    "connected_integrations": 3
  }
}
```

`GET /stats/autonomy` — action outcomes by autonomy level, success rate.

## Communications

* `GET /conversations?state=` — threads with participants, sources, state, messages.
* `GET /conversations/{id}`
* `GET /messages?limit=`
* `GET /events?limit=` — normalized inbox with processing status and trust level.
* `GET /events/{id}`

## Calendar

`GET /calendar?days=14`

```json
{
  "timezone": "America/New_York",
  "working_hours": {"start": "09:00", "end": "18:00"},
  "meetings": [{"id": "…", "title": "…", "starts_at": "…", "verification_state": "verified", "briefing": {}}],
  "busy_blocks": [{"starts_at": "…", "ends_at": "…", "label": "Deep work", "kind": "focus"}],
  "suggested_slots": [{"starts_at": "…", "ends_at": "…", "score": 66.5, "reasons": ["matches_requested_window"]}]
}
```

## Work

* `GET /tasks` — includes `risk` and `blocked_by_titles`.
* `PATCH /tasks/{id}` — `{ "status": "done" | "todo" | "in_progress" | "blocked" | "cancelled" }`
  (completing a task also fulfils its linked commitment).
* `GET /commitments` — split into `owed_to_you` and `owed_by_you`.
* `PATCH /commitments/{id}` — `{ "status": "fulfilled" | "dismissed" | "pending" | "overdue" | "broken" }`
* `GET /decisions`

## Memory

* `GET /memory?layer=&status=&q=&limit=` — `q` runs recall (keyword + cosine).
* `POST /memory/{id}/correct` — `{ "content": "…", "note": "…" }`
* `POST /memory/{id}/confirm`
* `DELETE /memory/{id}` — soft delete, audited, excluded from recall.

## Activity

* `GET /activity?category=&limit=` — audit entries, newest first.
* `GET /actions?limit=` / `GET /actions/{id}` — ledger with policy reasons and verification.
* `GET /workflows?limit=` / `GET /workflows/{id}` — steps, context, checkpoint.
* `POST /workflows/{id}/run` — resume a waiting/failed workflow (409 if kill switch).

## Control

* `GET /approvals` — `{ pending: [...], recent: [...] }`.
* `POST /approvals/{id}/decide` — `{ "approved": true, "note": "…" }`.
  Executes the action and resumes its workflow. 409 if already decided, or if the
  kill switch is engaged and you try to approve.
* `GET /policies` — user policies plus effective global settings.
* `PUT /policies` — merge policy keys (kill switch excluded by design).
* `POST /control/kill-switch` — `{ "active": true, "reason": "…" }`. Returns counts
  of cancelled actions and workflows.

## Integrations

* `GET /integrations` — status, scopes, capabilities, masked token reference.
* `POST /integrations/{provider}/reconnect`
* `POST /integrations/faults` — inject a deterministic provider fault:
  `{ "provider": "google_calendar", "operation": "create_calendar_event", "mode": "timeout_after_commit", "times": 1 }`
* `DELETE /integrations/faults`

## Simulation

* `GET /simulate/scenarios` — seven demo events.
* `POST /simulate` — `{ "scenario": "meeting_request" }` or
  `{ "body": "…", "subject": "…", "sender": "…" }`.
  Returns the event, the processing result (intent, confidence, summary, workflow
  status) and whether it was a duplicate.
* `POST /events/process?limit=10` — run the inbox (what the worker does).
