# NightOwl — Product Requirements

**Vision.** An intelligent personal operations agent that understands what is
happening across a user's digital life, remembers what matters, anticipates what
needs to happen next, and safely acts on the user's behalf.

**One line.** Your digital world, taken care of.

## Problem

Existing tools are reactive and siloed: you open email to discover what happened,
open a calendar to check availability, open a task manager to see work, and hold
the connections between them in your head. Nothing notices that Friday's
submission depends on a dataset that has not arrived, or that a conversation you
think is settled is actually waiting on someone.

## Target user

An individual knowledge worker with a dense, multi-tool week: a few active
projects, external partners, commitments made in writing, and no appetite for
managing another dashboard. They will delegate only if they can see, limit and
undo what the agent does.

## Product principles

1. **Context before action.** Never act on an isolated message when context could
   change the decision.
2. **Permission before execution.** Model confidence is not authority.
3. **Evidence before memory.** Anything remembered is traceable to a source.
4. **Verification before completion.** A submitted request is not a successful action.
5. **Recovery before retry.** Uncertain outcomes are reconciled, not repeated.
6. **Human control always.** Inspect, correct, approve, stop, revoke.

## Pillars and their product expression

| Pillar | User-visible capability |
| --- | --- |
| Communication intelligence | One conversation per topic across Gmail/Slack/GitHub, with intent, open questions and state |
| Scheduling intelligence | Meetings proposed from real constraints; a free slot is not automatically a suitable slot |
| Memory and commitments | "You promised X by Tuesday" with the message it came from, confidence, and correction |
| Proactive work | Deadline risk and blockers surfaced early, with a suggested next step |
| Controlled communication | Drafts, conditional acknowledgements, approvals for anything sensitive |
| Multi-platform coordination | One project context assembled from several tools |
| Reliability and control | Approval queue, kill switch, audit trail, action ledger with verification |

## The intelligence loop

`OBSERVE → UNDERSTAND → REMEMBER → ANTICIPATE → ACT → VERIFY → LEARN & RECOVER`

Event-driven, not continuously running: reasoning is invoked on relevant events,
scheduled checks and explicit requests. Idle time costs nothing.

## Autonomy levels

| Level | Examples | Gate |
| --- | --- | --- |
| Autonomous | Categorize, summarize, remember, create internal tasks | None beyond policy |
| Conditional | Routine acknowledgements, clear scheduling confirmations | Predefined user policy |
| Approval | Sensitive replies, external recipients, cancellations, ambiguity | Explicit user action |

A global ceiling narrows what any policy can grant. High risk and protected
recipients always require approval.

## Success metrics

| Metric | Target direction | Where it is measured |
| --- | --- | --- |
| Event processing success | → 100% | event inbox status |
| Intent extraction accuracy | ↑ | evaluation dataset + corrections |
| Commitment precision | ↑ | user dismissal rate |
| Action success rate | ↑ | action ledger |
| Duplicate action rate | → 0 | provider record count vs idempotency keys |
| Unauthorized action rate | **0** | policy denials vs executed actions |
| Recovery success rate | ↑ | reconciled vs escalated actions |
| Cost per workflow | ↓ | `workflow.llm_calls`, provider budget |
| User correction rate | ↓ | memory corrections per week |

The safety target that is not negotiable: **zero unauthorized external actions.**

## Scope of this milestone

**In:** the meeting lifecycle end to end; cross-platform conversation view;
commitments and deadline risk; memory with evidence and conflict handling;
approval queue, policies and kill switch; audit.

**Out (deliberately):** billing, team accounts, mobile clients, live OAuth
onboarding, model training, voice.

## Non-goals

NightOwl is not a chatbot, not a unified inbox with summaries, and not a
collection of independent automation scripts. If a capability cannot explain
itself or be stopped, it does not ship.
