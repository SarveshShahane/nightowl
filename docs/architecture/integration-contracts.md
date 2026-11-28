# Integration Contracts

Adapters are the only place provider knowledge is allowed to live
(`backend/app/integrations/`).

## The contract

```python
class IntegrationAdapter(Protocol):
    provider: str
    def capabilities(self) -> set[str]: ...
    def apply(self, kind, *, external_id, payload, idempotency_key) -> ExternalEffect: ...
    def read(self, kind, external_id) -> dict | None: ...
```

* `apply` performs exactly one effect and must be **idempotent on
  `idempotency_key`**.
* `read` returns the provider's current state, which is what verification compares
  against. A 200 from `apply` is not proof of anything.
* `capabilities()` is declared up front; the executor refuses an action whose
  capability is missing rather than discovering it at runtime.

## Action → provider mapping

| Action kind | Provider | Notes |
| --- | --- | --- |
| `send_email` | gmail | Requires at least one recipient; normalizes addresses |
| `create_calendar_event` | google_calendar | Requires `starts_at`/`ends_at` |
| `update_calendar_event` | google_calendar | Version bump on the provider record |
| `cancel_calendar_event` | google_calendar | High risk when multi-party |
| `post_message` | slack | Requires a channel |
| `create_comment` | github | Requires a repo |
| `create_task` | nightowl | Internal; verified by read-after-write |
| `write_memory` | nightowl | Internal |

Adding a provider is a registry change (`ACTION_PROVIDER`,
`PROVIDER_CAPABILITIES`) plus one adapter class. No intelligence or workflow code
changes.

## Error semantics

| Exception | Meaning | Executor behaviour |
| --- | --- | --- |
| `ProviderTimeout` | Response lost; effect may exist | Reconcile by reading provider state, retry only if absent |
| `ProviderRateLimited` | Temporary refusal, nothing applied | Back off, count as an attempt |
| `ProviderRejected` | Definitive refusal, nothing applied | Fail immediately, no retry |
| `CapabilityMissing` | Action unsupported by provider | Fail with a precondition reason |

Any other exception fails closed: the action is marked `failed`, an error audit
entry is written, and the workflow stops. It never loops.

## Inbound event normalization

| Source | Event type | Required fields |
| --- | --- | --- |
| gmail | `email.received` / `email.sent` | `id`, `from`, `subject`, `body`, `sent_at`, `thread_id` |
| slack | `slack.message` | `id`, `user`, `text`, `channel`, `ts` |
| github | `github.pull_request` | `id`/`number`, `author`, `title`, `body`, `repo` |
| google_calendar | `calendar.event_changed` | `id`, `organizer`, `summary`, `starts_at` |

Idempotency key: `"{source}:{type}:{external_id}"`. A replayed webhook returns the
original event row untouched.

## Adding live Gmail (the first real integration)

1. Add OAuth scopes `gmail.readonly`, `gmail.send`; store the refresh token via
   `core/security/crypto.encrypt_token`.
2. Implement `GmailLiveAdapter.apply/read` against the Gmail API, mapping
   `send_email` to `users.messages.send` and `read` to `users.messages.get`.
3. Publish `users.watch` to a Pub/Sub push endpoint; the handler calls
   `events.ingest.ingest` with the normalized payload — nothing else changes.
4. Switch `INTEGRATION_MODE=live`; keep the mock adapter for tests.

The rest of the system already behaves correctly: policy gates outbound mail,
verification re-reads the message, and duplicates are impossible because the
`Message-ID` header becomes the idempotency key.

## What is deliberately not claimed

The WhatsApp Business Cloud API is not a way to read a personal WhatsApp inbox.
NightOwl does not and will not automate WhatsApp Web; that would be an unaudited
unofficial client operating on a user's account.
