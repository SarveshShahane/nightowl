"""Integration contracts.

An adapter is the only place provider-specific knowledge is allowed to live. The
intelligence and workflow layers speak in capabilities ("create a calendar
event"), never in Gmail or Google Calendar API terms.

Two rules encoded here:
  * An adapter declares what it can do. The executor refuses actions whose
    capability is missing rather than discovering it at runtime.
  * A timeout is ambiguous, not a failure. `ProviderTimeout` means "the effect
    may or may not have been applied"; only `verify()` can settle that.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.core import constants as C


class ProviderError(Exception):
    """Base class for integration failures."""

    retryable = False


class ProviderTimeout(ProviderError):
    """The response was lost. The effect may have been applied — reconcile first."""

    retryable = True


class ProviderRateLimited(ProviderError):
    retryable = True

    def __init__(self, message: str, retry_after_seconds: int = 30):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ProviderRejected(ProviderError):
    """A definitive rejection: the provider refused and applied nothing."""

    retryable = False


class CapabilityMissing(ProviderError):
    """The connected provider does not support this action kind."""


@dataclass
class ExternalEffect:
    provider: str
    kind: str
    external_id: str
    applied: bool
    detail: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class IntegrationAdapter(Protocol):
    provider: str

    def capabilities(self) -> set[str]: ...

    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect: ...

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None: ...


# Which provider owns which capability. Adding a provider is a registry change,
# not an intelligence change.
ACTION_PROVIDER: dict[str, str] = {
    C.ACTION_SEND_EMAIL: "gmail",
    C.ACTION_CREATE_EVENT: "google_calendar",
    C.ACTION_UPDATE_EVENT: "google_calendar",
    C.ACTION_CANCEL_EVENT: "google_calendar",
    C.ACTION_POST_MESSAGE: "slack",
    C.ACTION_CREATE_COMMENT: "github",
    C.ACTION_APPROVE_PR: "github",
    C.ACTION_REJECT_PR: "github",
    C.ACTION_CREATE_TASK: "nightowl",
    C.ACTION_REMEMBER: "nightowl",
}

# Capabilities documented per provider, surfaced in the UI so users can see what
# each connection is actually allowed to do.
PROVIDER_CAPABILITIES: dict[str, set[str]] = {
    "gmail": {C.ACTION_SEND_EMAIL},
    "google_calendar": {
        C.ACTION_CREATE_EVENT,
        C.ACTION_UPDATE_EVENT,
        C.ACTION_CANCEL_EVENT,
    },
    "slack": {C.ACTION_POST_MESSAGE},
    "github": {
        C.ACTION_CREATE_COMMENT,
        C.ACTION_CREATE_TASK,
        C.ACTION_APPROVE_PR,
        C.ACTION_REJECT_PR,
    },
    "nightowl": {C.ACTION_CREATE_TASK, C.ACTION_REMEMBER},
}

PROVIDER_LABELS = {
    "gmail": "Gmail",
    "google_calendar": "Google Calendar",
    "slack": "Slack",
    "github": "GitHub",
    "nightowl": "NightOwl",
}
