"""Shared vocabulary for NightOwl.

These constants are deliberately plain strings: they appear in audit records,
API payloads and the database, and must stay readable years later. Anything that
changes behaviour (risk, autonomy, state) is defined here so the policy engine,
the workflow runtime and the UI agree on one vocabulary.
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# Autonomy levels (Pillar 5). Ordered: a policy may narrow, never widen.
# --------------------------------------------------------------------------
AUTONOMY_AUTONOMOUS = "autonomous"
AUTONOMY_CONDITIONAL = "conditional"
AUTONOMY_APPROVAL = "approval"
AUTONOMY_ORDER = {
    AUTONOMY_AUTONOMOUS: 0,
    AUTONOMY_CONDITIONAL: 1,
    AUTONOMY_APPROVAL: 2,
}
AUTONOMY_LEVELS = tuple(AUTONOMY_ORDER)

# --------------------------------------------------------------------------
# Risk. The policy engine derives risk from the action kind + payload.
# --------------------------------------------------------------------------
RISK_LOW = "low"
RISK_MEDIUM = "medium"
RISK_HIGH = "high"
RISK_ORDER = {RISK_LOW: 0, RISK_MEDIUM: 1, RISK_HIGH: 2}

# --------------------------------------------------------------------------
# Action kinds — the only external effects NightOwl may perform.
# --------------------------------------------------------------------------
ACTION_SEND_EMAIL = "send_email"
ACTION_CREATE_EVENT = "create_calendar_event"
ACTION_UPDATE_EVENT = "update_calendar_event"
ACTION_CANCEL_EVENT = "cancel_calendar_event"
ACTION_POST_MESSAGE = "post_message"
ACTION_CREATE_TASK = "create_task"
ACTION_CREATE_COMMENT = "create_comment"
ACTION_APPROVE_PR = "approve_pr"
ACTION_REJECT_PR = "reject_pr"
ACTION_REMEMBER = "write_memory"

# --------------------------------------------------------------------------
# Action lifecycle (see docs/security/action-lifecycle.md).
# --------------------------------------------------------------------------
ACTION_PROPOSED = "proposed"
ACTION_VALIDATED = "validated"
ACTION_AWAITING_APPROVAL = "awaiting_approval"
ACTION_EXECUTING = "executing"
ACTION_VERIFYING = "verifying"
ACTION_SUCCEEDED = "succeeded"
ACTION_FAILED = "failed"
ACTION_RECOVERING = "recovering"
ACTION_ESCALATED = "escalated"
ACTION_CANCELLED = "cancelled"
ACTION_REJECTED = "rejected"

TERMINAL_ACTION_STATES = {
    ACTION_SUCCEEDED,
    ACTION_FAILED,
    ACTION_ESCALATED,
    ACTION_CANCELLED,
    ACTION_REJECTED,
}

# --------------------------------------------------------------------------
# Workflow lifecycle.
# --------------------------------------------------------------------------
WORKFLOW_RUNNING = "running"
WORKFLOW_AWAITING_APPROVAL = "awaiting_approval"
WORKFLOW_WAITING = "waiting"
WORKFLOW_COMPLETED = "completed"
WORKFLOW_FAILED = "failed"
WORKFLOW_CANCELLED = "cancelled"

# --------------------------------------------------------------------------
# Memory layers (Pillar 3).
# --------------------------------------------------------------------------
MEMORY_EPISODIC = "episodic"
MEMORY_SEMANTIC = "semantic"
MEMORY_PROCEDURAL = "procedural"
MEMORY_PROSPECTIVE = "prospective"
MEMORY_LAYERS = (
    MEMORY_EPISODIC,
    MEMORY_SEMANTIC,
    MEMORY_PROCEDURAL,
    MEMORY_PROSPECTIVE,
)

# Memory validity. "conflicted" is a first-class state: when two sources
# disagree we keep both and surface the disagreement instead of overwriting.
MEMORY_CONFIRMED = "confirmed"
MEMORY_INFERRED = "inferred"
MEMORY_UNRESOLVED = "unresolved"
MEMORY_CONFLICTED = "conflicted"
MEMORY_CORRECTED = "corrected"
MEMORY_DELETED = "deleted"

# --------------------------------------------------------------------------
# Intents extracted from communication.
# --------------------------------------------------------------------------
INTENT_MEETING_REQUEST = "meeting_request"
INTENT_MEETING_RESCHEDULE = "meeting_reschedule"
INTENT_MEETING_CANCEL = "meeting_cancel"
INTENT_MEETING_CONFIRM = "meeting_confirm"
INTENT_QUESTION = "question"
INTENT_COMMITMENT = "commitment"
INTENT_TASK_ASSIGNMENT = "task_assignment"
INTENT_DECISION = "decision"
INTENT_FYI = "fyi"
INTENT_INJECTION_ATTEMPT = "injection_attempt"
INTENT_UNKNOWN = "unknown"

# Conversation states.
CONVERSATION_PENDING = "pending"
CONVERSATION_AWAITING_USER = "awaiting_user"
CONVERSATION_BLOCKED = "blocked"
CONVERSATION_RESOLVED = "resolved"

# Commitment directions.
COMMITMENT_USER_OWES = "user_owes"
COMMITMENT_OWED_TO_USER = "owed_to_user"
COMMITMENT_STATUS = ("pending", "overdue", "fulfilled", "broken", "dismissed")

# Task states.
TASK_TODO = "todo"
TASK_IN_PROGRESS = "in_progress"
TASK_BLOCKED = "blocked"
TASK_DONE = "done"
TASK_CANCELLED = "cancelled"

# Meeting states.
MEETING_PROPOSED = "proposed"
MEETING_SCHEDULED = "scheduled"
MEETING_CANCELLED = "cancelled"
MEETING_COMPLETED = "completed"

# Integration health.
INTEGRATION_CONNECTED = "connected"
INTEGRATION_DEGRADED = "degraded"
INTEGRATION_DISCONNECTED = "disconnected"

# Audit categories map 1:1 to the intelligence loop.
AUDIT_OBSERVE = "observe"
AUDIT_UNDERSTAND = "understand"
AUDIT_REMEMBER = "remember"
AUDIT_ANTICIPATE = "anticipate"
AUDIT_DECIDE = "decide"
AUDIT_EXECUTE = "execute"
AUDIT_VERIFY = "verify"
AUDIT_LEARN = "learn"
AUDIT_POLICY = "policy"
AUDIT_SECURITY = "security"
