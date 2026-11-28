"""Request bodies. Responses are plain dicts built by serializers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SimulationRequest(BaseModel):
    scenario: str | None = None
    source: str = "gmail"
    sender: str | None = None
    subject: str | None = None
    body: str | None = None
    thread_key: str | None = None
    direction: Literal["inbound", "outbound"] = "inbound"


class ApprovalDecision(BaseModel):
    approved: bool
    note: str | None = None


class TaskUpdate(BaseModel):
    status: Literal["todo", "in_progress", "blocked", "done", "cancelled"] | None = None
    priority: Literal["low", "normal", "high"] | None = None


class CommitmentUpdate(BaseModel):
    status: Literal["pending", "overdue", "fulfilled", "broken", "dismissed"]


class MemoryCorrection(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    note: str | None = None


class PolicyUpdate(BaseModel):
    policies: dict[str, Any]


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str | None = None


class FaultInjection(BaseModel):
    provider: str
    operation: str
    mode: Literal[
        "timeout_after_commit",
        "timeout_before_commit",
        "rate_limit",
        "reject",
    ]
    times: int = 1
