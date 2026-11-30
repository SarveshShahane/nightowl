"""Workflow registry.

Adding a workflow is additive: define steps, register them here, and the runtime,
API and worker pick it up. Nothing in the orchestrator needs to know the steps.
"""

from __future__ import annotations

from app.workflows import dynamic_ops as ops
from app.workflows import followup_nudge as nudge
from app.workflows import inbox_reply as reply
from app.workflows import meeting_change as change
from app.workflows import meeting_lifecycle as meeting
from app.workflows.runtime import DbWorkflowRuntime, WorkflowDefinition

MEETING_LIFECYCLE = "meeting_lifecycle"
MEETING_CHANGE = "meeting_change"
INBOX_REPLY = "inbox_reply"
FOLLOWUP_NUDGE = "followup_nudge"
DYNAMIC_OPS = "dynamic_ops"

DEFINITIONS: dict[str, WorkflowDefinition] = {
    MEETING_LIFECYCLE: WorkflowDefinition(
        kind=MEETING_LIFECYCLE,
        steps=[
            ("gather_context", meeting.gather_context),
            ("choose_time", meeting.choose_time),
            ("prepare_event_action", meeting.prepare_event_action),
            ("execute_event_action", meeting.execute_event_action),
            ("verify_event", meeting.verify_event),
            # Briefing before the email: if the confirmation has to wait for
            # approval, the user should still get the preparation material.
            ("prepare_briefing", meeting.prepare_briefing),
            ("send_confirmation", meeting.send_confirmation),
            ("record_followups", meeting.record_followups),
        ],
    ),
    MEETING_CHANGE: WorkflowDefinition(
        kind=MEETING_CHANGE,
        steps=[
            ("locate_meeting", change.locate_meeting),
            ("choose_new_time", change.choose_new_time),
            ("prepare_change_action", change.prepare_change_action),
            ("execute_change_action", change.execute_change_action),
            ("send_change_notice", change.send_change_notice),
            ("record_change_outcome", change.record_change_outcome),
        ],
    ),
    INBOX_REPLY: WorkflowDefinition(
        kind=INBOX_REPLY,
        steps=[
            ("gather_reply_context", reply.gather_reply_context),
            ("draft_reply", reply.draft_reply),
            ("propose_and_send_reply", reply.propose_and_send_reply),
            ("record_reply_outcome", reply.record_reply_outcome),
        ],
    ),
    FOLLOWUP_NUDGE: WorkflowDefinition(
        kind=FOLLOWUP_NUDGE,
        steps=[
            ("check_commitment_state", nudge.check_commitment_state),
            ("compose_and_propose_nudge", nudge.compose_and_propose_nudge),
            ("execute_nudge", nudge.execute_nudge),
        ],
    ),
    DYNAMIC_OPS: WorkflowDefinition(
        kind=DYNAMIC_OPS,
        steps=[
            ("gather_ops_context", ops.gather_ops_context),
            ("execute_internal_ops", ops.execute_internal_ops),
            ("propose_and_deliver_response", ops.propose_and_deliver_response),
            ("record_ops_outcome", ops.record_ops_outcome),
        ],
    ),
}


def get_runtime() -> DbWorkflowRuntime:
    return DbWorkflowRuntime(DEFINITIONS)
