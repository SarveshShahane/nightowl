"""Workflow registry.

Adding a workflow is additive: define steps, register them here, and the runtime,
API and worker pick it up. Nothing in the orchestrator needs to know the steps.
"""

from __future__ import annotations

from app.workflows import meeting_lifecycle as meeting
from app.workflows.runtime import DbWorkflowRuntime, WorkflowDefinition

MEETING_LIFECYCLE = "meeting_lifecycle"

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
}


def get_runtime() -> DbWorkflowRuntime:
    return DbWorkflowRuntime(DEFINITIONS)
