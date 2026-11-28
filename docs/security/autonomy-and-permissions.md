# Autonomy, Permissions and Safety

## Who decides what

| Concern | Owner | Location |
| --- | --- | --- |
| What is likely happening | Reasoning provider | `app/intelligence` |
| Whether an action is allowed | Policy engine | `app/core/policies/engine.py` |
| Whether an effect happened | Verification | `app/execution/verification.py` |
| Whether to keep going | Runtime + kill switch | `app/workflows/runtime.py`, `app/core/control.py` |

The model never holds authority. Its output is a proposal that is validated into
dataclasses and then judged by ordinary code.

## Policy precedence

1. **Kill switch active** → deny every external effect.
2. **Hard deny** → outbound blocked, blocked recipients, private documents.
3. **Protected people** → always approval (professors, legal, anyone you name).
4. **High risk** → always approval (`require_approval_for_high_risk`).
5. **Autonomy mapping** → per-action-kind, user-overridable.
6. **Global ceiling** → narrows autonomy, never widens it.
7. **Context** → quiet hours, focus overlap, daily autonomous budget, ambiguity.

Every verdict returns machine-readable reason codes, rendered in the UI as plain
language. "Why did it ask me?" is answerable without reading a prompt.

## Risk derivation

| Signal | Effect |
| --- | --- |
| Sensitive markers (wire transfer, password, contract, legal) | high |
| Confidential project or payload | high |
| Multi-party cancellation | high |
| External recipient | medium |
| Protected recipient | medium → approval |
| Large meeting (6+ attendees) | medium |
| Everything else | low |

## Prompt injection defence

External content is data, always.

1. `prompt_guard.scan()` strips invisible characters and matches known patterns
   (override instructions, system-prompt extraction, role hijack, credential
   requests, bulk exfiltration, tool invocation, artificial urgency).
2. Suspicious events are stored for audit but **quarantined**: the orchestrator
   returns "no action taken" without creating any action.
3. Guarded text is passed to a model inside an explicit `<untrusted>` envelope.
4. Even a successful injection cannot act: it would still need to pass the policy
   engine, and policy never reads instructions from content.

## Kill switch

Engaging it: sets the durable `kill_switch` policy flag, cancels every non-terminal
action, parks running workflows as cancelled, and writes a critical audit entry.
Release requires an explicit user action. Process restarts do not clear it.

## Approval model

* One approval row per gate; decisions are immutable.
* Approving re-validates policy at execution time — the world may have changed.
* Rejecting cancels the action and parks its workflow.
* Approving is refused while the kill switch is engaged.
* Approval never means "skip verification".

## Secrets and isolation

* Refresh tokens are encrypted at rest (Fernet derived from
  `TOKEN_ENCRYPTION_KEY`) and only a masked fingerprint is ever serialized.
* Every query is scoped by `user_id`; `assert_owner` returns 404 (not 403) for
  another tenant's records so existence is not leaked.
* API keys stay server-side; the browser only ever sees derived, policy-shaped data.
* `CORS` is an explicit allowlist.

## Audit

Append-only, category-tagged, with detail payloads: the observed event and guard
result, the understanding with confidence, each policy verdict, every action
transition, the verification result, and every user correction. The kill switch
does not delete records.

## Known gaps

* No delegated or multi-approver roles.
* No rate limiting at the HTTP edge yet (provider-side limits are handled).
* No retention policy UI; deletion is per-memory and per-user by database policy.
* Data residency and encryption-in-transit are deployment concerns, not handled here.
