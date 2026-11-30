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


class TrapPackRunRequest(BaseModel):
    file: str | None = None
    use_llm: bool = False


class WorkspaceQuestionRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    project_id: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)


class TranscriptIngestRequest(BaseModel):
    transcript: str = Field(min_length=5, max_length=25000)
    project_id: str | None = None
    title: str | None = None


class ApprovalDecision(BaseModel):
    approved: bool
    note: str | None = None
    edited_payload: dict[str, Any] | None = None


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


class GitHubPRDecisionRequest(BaseModel):
    repo: str = Field(min_length=3, max_length=200)
    issue_number: int = Field(ge=1)
    decision: Literal["accept", "approve_only", "reject"]
    comment: str = Field(default="", max_length=4000)
    merge_method: Literal["merge", "squash", "rebase"] = "merge"
    conversation_id: str | None = None


class SlackSendRequest(BaseModel):
    channel: str = Field(min_length=2, max_length=200)
    text: str = Field(min_length=1, max_length=4000)
    thread_ts: str | None = None
    slack_user_id: str | None = None
    as_bot: bool = True
    conversation_id: str | None = None
