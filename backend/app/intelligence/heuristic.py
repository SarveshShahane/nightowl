"""Deterministic understanding.

This is the default reasoning provider. It is intentionally rule-based: it is
fast, free, explainable and reproducible in tests. It is also the floor that the
LLM provider must beat — every LLM result is validated against the same shape and
falls back here on failure.

The pipeline is deliberately narrow:
  classify intent  →  extract entities  →  attach evidence + confidence
No decisions and no actions are made here.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

from app.core import constants as C
from app.intelligence.temporal import TimeWindow, detect_duration_minutes, parse_deadline, parse_window

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")

MEETING_RE = re.compile(
    r"\b(meet|meeting|sync|catch up|chat|discuss|huddle|availability|"
    r"(?:phone|video|quick|zoom|teams|intro|follow[- ]?up)\s+call|"
    r"(?:jump|hop|get)\s+on\s+a\s+call|call\s+(?:with|at|on|for|to discuss)|"
    r"free (on|at|this)|calendar invite|schedule (a|our|the)|book (a|some) time)\b",
    re.I,
)
QUESTION_RE = re.compile(r"\?|\b(could|can|would|will) you\b", re.I)
REQUEST_RE = re.compile(
    r"\b(can|could|would|will) you\b|\bplease\b|\bneed you to\b|\bmind\b", re.I
)
USER_PROMISE_RE = re.compile(
    r"\b(i'll|i will|i can|i'm going to|i am going to|let me)\b", re.I
)
OTHER_PROMISE_RE = re.compile(r"\b(we'll|we will|i'll|i will|he'll|she'll|they'll)\b", re.I)
DECISION_RE = re.compile(
    r"\b(we decided|we agreed|let's go with|going with|approved|signed off|final decision)\b",
    re.I,
)
URGENT_RE = re.compile(r"\b(urgent|asap|immediately|today|eod|deadline|blocking|blocked)\b", re.I)
FYI_RE = re.compile(r"\b(fyi|for your information|no action needed|just letting you know)\b", re.I)
CI_FAILURE_RE = re.compile(
    r"\b(workflow run failed|ci_activity|build failed|checks? failed|deployment failed|pipeline failed|outage)\b",
    re.I,
)
ACTION_VERB_REQUEST_RE = re.compile(
    r"^(?:review|check|fix|update|deploy|merge|send|share|prepare|verify|test|investigate|look at|follow up on)\b",
    re.I,
)
FINANCE_RE = re.compile(r"(\$|usd|eur|invoice|payment|wire|budget|contract)", re.I)
RESCHEDULE_RE = re.compile(
    r"\b(reschedule|move (?:our|the|this)|push (?:it |this |the meeting )?back|"
    r"shift (?:our|the|this)|postpone|different time|change (?:the |our )?time)\b",
    re.I,
)
CANCEL_RE = re.compile(
    r"\b(cancel (?:our|the|this)|call off|won't be able to make|can't make (?:it|our|the)|"
    r"need to cancel|skip this week)\b",
    re.I,
)
CONFIRM_RE = re.compile(
    r"\b(confirmed for|works for me|that works|sounds good|see you then|count me in)\b",
    re.I,
)


@dataclass
class CommitmentSignal:
    direction: str
    description: str
    deadline: datetime | None
    confidence: float
    evidence: str
    counterparty_hint: str | None = None


@dataclass
class MeetingSignal:
    purpose: str
    title: str
    window: TimeWindow | None
    duration_minutes: int
    ambiguous: bool
    evidence: str
    timezone_hint: str | None = None


@dataclass
class TaskSignal:
    title: str
    owner: str  # "user" | "other"
    due_at: datetime | None
    confidence: float
    evidence: str


@dataclass
class ActionSuggestion:
    kind: str  # "create_task" | "remember" | "reply" | "post_message" | "create_comment" | "send_email"
    title: str
    body: str = ""
    channel: str | None = None
    priority: str = "normal"
    reason: str = ""
    confidence: float = 0.7


@dataclass
class Analysis:
    intent: str
    confidence: float
    urgency: str
    requires_response: bool
    rationale: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    meeting: MeetingSignal | None = None
    commitments: list[CommitmentSignal] = field(default_factory=list)
    tasks: list[TaskSignal] = field(default_factory=list)
    project_hint: str | None = None
    decision: str | None = None
    suggested_actions: list[ActionSuggestion] = field(default_factory=list)
    memory_notes: list[dict[str, str]] = field(default_factory=list)
    reply_draft: str | None = None
    provider: str = "heuristic"

    def as_dict(self) -> dict:
        return {
            "intent": self.intent,
            "confidence": round(self.confidence, 3),
            "urgency": self.urgency,
            "requires_response": self.requires_response,
            "rationale": self.rationale,
            "evidence": self.evidence,
            "meeting": (
                {
                    "purpose": self.meeting.purpose,
                    "title": self.meeting.title,
                    "duration_minutes": self.meeting.duration_minutes,
                    "ambiguous": self.meeting.ambiguous,
                    "window": (
                        {
                            "start": self.meeting.window.start.isoformat(),
                            "end": self.meeting.window.end.isoformat(),
                            "confidence": self.meeting.window.confidence,
                        }
                        if self.meeting.window
                        else None
                    ),
                    "evidence": self.meeting.evidence,
                    "timezone_hint": self.meeting.timezone_hint,
                }
                if self.meeting
                else None
            ),
            "commitments": [
                {
                    "direction": c.direction,
                    "description": c.description,
                    "deadline": c.deadline.isoformat() if c.deadline else None,
                    "confidence": round(c.confidence, 3),
                    "evidence": c.evidence,
                }
                for c in self.commitments
            ],
            "tasks": [
                {
                    "title": t.title,
                    "owner": t.owner,
                    "due_at": t.due_at.isoformat() if t.due_at else None,
                    "confidence": round(t.confidence, 3),
                    "evidence": t.evidence,
                }
                for t in self.tasks
            ],
            "decision": self.decision,
            "suggested_actions": [
                {
                    "kind": a.kind,
                    "title": a.title,
                    "body": a.body,
                    "channel": a.channel,
                    "priority": a.priority,
                    "reason": a.reason,
                    "confidence": round(a.confidence, 3),
                }
                for a in self.suggested_actions
            ],
            "memory_notes": self.memory_notes,
            "reply_draft": self.reply_draft,
            "provider": self.provider,
        }


def analyze(
    *,
    subject: str | None,
    body: str,
    sender: str | None,
    now: datetime,
    timezone: str = "UTC",
    direction: str = "inbound",
    known_projects: list[str] | None = None,
    source: str = "email",
) -> Analysis:
    text = f"{subject or ''}. {body}".strip()
    lowered = text.lower()
    sentences = [s.strip() for s in SENTENCE_SPLIT.split(text) if s.strip()]
    rationale: list[str] = []

    is_github = source == "github"
    is_ci_failure = bool(CI_FAILURE_RE.search(lowered))

    # ---- intent ---------------------------------------------------------
    confidence = 0.5
    intent = C.INTENT_FYI

    meeting_evidence = ""
    if not is_github and not is_ci_failure:
        for sentence in sentences:
            if MEETING_RE.search(sentence):
                meeting_evidence = sentence
                break

    promise_sentences = [s for s in sentences if _promise_re(direction).search(s)]
    request_sentences = [
        s
        for s in sentences
        if REQUEST_RE.search(s) or (direction == "inbound" and not is_github and ACTION_VERB_REQUEST_RE.search(s))
    ]
    has_sched_context = bool(
        not is_github
        and not is_ci_failure
        and (
            meeting_evidence
            or (subject and MEETING_RE.search(subject))
            or re.search(
                r"\b(?:video|phone|zoom|teams|review|sync|our|the|this|a)\s+call\b"
                r"|\bcall\s+(?:with|at|on|for|to discuss)\b"
                r"|\b(meeting|sync|huddle|calendar|invite|slot|session|standup|1:1|catch[- ]?up|this week|tomorrow|today)\b",
                f"{subject or ''} {text}".lower(),
            )
            or parse_window(text, now, timezone) is not None
        )
    )

    if is_ci_failure:
        intent = C.INTENT_TASK_ASSIGNMENT
        confidence = 0.85
        rationale.append("CI or deployment failure detected; tracking investigation task.")
    elif CANCEL_RE.search(lowered) and has_sched_context:
        intent = C.INTENT_MEETING_CANCEL
        confidence = 0.87
        rationale.append("Cancellation language detected in a scheduling context.")
    elif RESCHEDULE_RE.search(lowered) and has_sched_context:
        intent = C.INTENT_MEETING_RESCHEDULE
        confidence = 0.87
        rationale.append("Rescheduling language detected with scheduling context.")
    elif CONFIRM_RE.search(lowered) and has_sched_context:
        intent = C.INTENT_MEETING_CONFIRM
        confidence = 0.84
        rationale.append("Confirmation of a proposed meeting or time.")
    elif meeting_evidence:
        intent = C.INTENT_MEETING_REQUEST
        confidence = 0.88
        rationale.append("Meeting language detected with a scheduling signal.")
    elif request_sentences:
        intent = C.INTENT_TASK_ASSIGNMENT
        confidence = 0.72
        rationale.append("Addressed to the user as an actionable request.")
    elif is_github and direction == "inbound" and not FYI_RE.search(lowered):
        intent = C.INTENT_TASK_ASSIGNMENT
        confidence = 0.72
        rationale.append("Active inbound GitHub pull request/issue requires review.")
    elif promise_sentences:
        intent = C.INTENT_COMMITMENT
        confidence = 0.7
        rationale.append("Contains a first-person future commitment.")
    elif DECISION_RE.search(lowered):
        intent = C.INTENT_DECISION
        confidence = 0.66
        rationale.append("States an agreed or decided outcome.")
    elif QUESTION_RE.search(text):
        intent = C.INTENT_QUESTION
        confidence = 0.62
        rationale.append("Direct question requiring an answer.")
    elif FYI_RE.search(lowered):
        intent = C.INTENT_FYI
        confidence = 0.8
        rationale.append("Explicitly marked as informational.")
    else:
        confidence = 0.4
        rationale.append("No strong intent signal; defaulting to informational.")

    # ---- urgency / response --------------------------------------------
    urgency = "high" if (URGENT_RE.search(lowered) or is_ci_failure) else "normal"
    if FINANCE_RE.search(lowered):
        urgency = "high" if urgency == "high" else "normal"
    requires_response = (
        intent == C.INTENT_MEETING_CONFIRM
        or (
            bool(QUESTION_RE.search(text))
            and intent
            in (
                C.INTENT_QUESTION,
                C.INTENT_MEETING_REQUEST,
                C.INTENT_MEETING_RESCHEDULE,
                C.INTENT_MEETING_CANCEL,
                C.INTENT_TASK_ASSIGNMENT,
            )
        )
        or (
            intent == C.INTENT_TASK_ASSIGNMENT
            and direction == "inbound"
            and not is_ci_failure
            and not is_github
        )
    )

    # ---- commitment extraction -----------------------------------------
    commitments: list[CommitmentSignal] = []
    for sentence in promise_sentences:
        deadline, deadline_conf = parse_deadline(sentence, now, timezone)
        direction_kind = (
            C.COMMITMENT_USER_OWES if direction == "outbound" else C.COMMITMENT_OWED_TO_USER
        )
        commitments.append(
            CommitmentSignal(
                direction=direction_kind,
                description=_clean_commitment(sentence),
                deadline=deadline,
                confidence=min(0.95, 0.62 + (0.25 if deadline else 0.0) + deadline_conf * 0.1),
                evidence=sentence[:240],
                counterparty_hint=sender,
            )
        )

    for sentence in request_sentences:
        if any(_same_sentence(sentence, c.evidence) for c in commitments):
            continue
        if intent in (
            C.INTENT_MEETING_REQUEST,
            C.INTENT_MEETING_RESCHEDULE,
            C.INTENT_MEETING_CANCEL,
        ) and (
            MEETING_RE.search(sentence)
            or RESCHEDULE_RE.search(sentence)
            or CANCEL_RE.search(sentence)
        ):
            continue
        deadline, deadline_conf = parse_deadline(sentence, now, timezone)
        commitments.append(
            CommitmentSignal(
                direction=C.COMMITMENT_USER_OWES,
                description=_clean_commitment(sentence),
                deadline=deadline,
                confidence=min(0.9, 0.55 + (0.2 if deadline else 0.0) + deadline_conf * 0.1),
                evidence=sentence[:240],
                counterparty_hint=sender,
            )
        )

    # ---- meeting --------------------------------------------------------
    meeting: MeetingSignal | None = None
    if intent in (
        C.INTENT_MEETING_REQUEST,
        C.INTENT_MEETING_RESCHEDULE,
        C.INTENT_MEETING_CANCEL,
    ) or (meeting_evidence and intent != C.INTENT_FYI):
        tz_hint = _detect_timezone_hint(text)
        window = parse_window(text, now, tz_hint or timezone)
        purpose = _meeting_purpose(subject, body)
        meeting = MeetingSignal(
            purpose=purpose,
            title=_title_from_purpose(purpose),
            window=window,
            duration_minutes=detect_duration_minutes(text),
            ambiguous=window is None or window.confidence < 0.6,
            evidence=(meeting_evidence or text)[:300],
            timezone_hint=tz_hint,
        )

    # ---- tasks ----------------------------------------------------------
    tasks: list[TaskSignal] = []
    if is_ci_failure:
        tasks.append(
            TaskSignal(
                title=f"Investigate CI failure: {_meeting_purpose(subject, body)[:90]}",
                owner="user",
                due_at=None,
                confidence=0.82,
                evidence=(subject or body)[:240],
            )
        )
    elif is_github and direction == "inbound" and intent == C.INTENT_TASK_ASSIGNMENT and not request_sentences:
        tasks.append(
            TaskSignal(
                title=f"Review PR: {_meeting_purpose(subject, body)[:95]}",
                owner="user",
                due_at=None,
                confidence=0.76,
                evidence=(subject or body)[:240],
            )
        )
    elif intent == C.INTENT_TASK_ASSIGNMENT:
        for sentence in request_sentences[:2]:
            deadline, _ = parse_deadline(sentence, now, timezone)
            tasks.append(
                TaskSignal(
                    title=_task_title(sentence),
                    owner="user",
                    due_at=deadline,
                    confidence=0.68,
                    evidence=sentence[:240],
                )
            )

    # ---- project hint ---------------------------------------------------
    project_hint = None
    for name in known_projects or []:
        if name and name.lower() in lowered:
            project_hint = name
            break

    decision = None
    if intent == C.INTENT_DECISION:
        for sentence in sentences:
            if DECISION_RE.search(sentence):
                decision = sentence[:240]
                break

    # ---- dynamic suggested actions & durable memories -------------------
    suggested_actions: list[ActionSuggestion] = []
    for t in tasks[:2]:
        suggested_actions.append(
            ActionSuggestion(
                kind=C.ACTION_CREATE_TASK,
                title=t.title,
                body=t.evidence,
                priority=urgency,
                reason="Actionable item extracted from message",
                confidence=t.confidence,
            )
        )
    if decision:
        suggested_actions.append(
            ActionSuggestion(
                kind=C.ACTION_REMEMBER,
                title=f"Decision: {(subject or decision)[:90]}",
                body=decision,
                priority="normal",
                reason="Confirmed decision captured for future Q&A",
                confidence=confidence,
            )
        )
    if requires_response and direction == "inbound":
        suggested_actions.append(
            ActionSuggestion(
                kind="reply",
                title=subject or "Reply",
                body="",
                priority=urgency,
                reason="Inbound request or question warrants a reply",
                confidence=confidence,
            )
        )

    evidence = [meeting_evidence] if meeting_evidence else []
    evidence += [s[:200] for s in request_sentences[:2]]
    evidence += [c.evidence for c in commitments[:2]]

    return Analysis(
        intent=intent,
        confidence=round(confidence, 2),
        urgency=urgency,
        requires_response=requires_response,
        rationale=rationale,
        evidence=[e for e in evidence if e],
        meeting=meeting,
        commitments=commitments[:3],
        tasks=tasks,
        project_hint=project_hint,
        decision=decision,
        suggested_actions=suggested_actions,
    )


def _promise_re(direction: str) -> re.Pattern[str]:
    return USER_PROMISE_RE if direction == "outbound" else OTHER_PROMISE_RE


def _same_sentence(a: str, b: str) -> bool:
    return a.strip()[:60] == b.strip()[:60]


def _clean_commitment(sentence: str) -> str:
    text = sentence.strip()
    text = re.sub(r"^(hi|hey|hello)[,! ]+", "", text, flags=re.I)
    return text[:200]


def _meeting_purpose(subject: str | None, body: str) -> str:
    if subject:
        cleaned = re.sub(r"^(re|fwd):\s*", "", subject, flags=re.I).strip()
        if cleaned:
            return cleaned[:120]
    lowered = body.lower()
    match = re.search(r"(?:about|regarding|on|to discuss)\s+([^.?!\n]{3,80})", lowered)
    if match:
        return match.group(1).strip()[:120]
    return "Discussion"


def _title_from_purpose(purpose: str) -> str:
    words = purpose.split()
    title = " ".join(words[:8])
    return title[:80] if title else "Meeting"


def _detect_timezone_hint(text: str) -> str | None:
    lowered = text.lower()
    if re.search(r"\b(ist|india standard time|indian standard time)\b", lowered):
        return "Asia/Kolkata"
    if re.search(r"\b(uk time|london time|bst|gmt)\b", lowered):
        return "Europe/London"
    if re.search(r"\b(utc)\b", lowered):
        return "UTC"
    if re.search(r"\b(cet|cest|central european time)\b", lowered):
        return "Europe/Berlin"
    if re.search(r"\b(jst|tokyo time)\b", lowered):
        return "Asia/Tokyo"
    if re.search(r"\b(sgt|singapore time)\b", lowered):
        return "Asia/Singapore"
    if re.search(r"\b(aest|aedt|sydney time)\b", lowered):
        return "Australia/Sydney"
    if re.search(r"\b(pacific time|pst|pdt)\b", lowered):
        return "America/Los_Angeles"
    if re.search(r"\b(eastern time|est|edt)\b", lowered):
        return "America/New_York"
    if re.search(r"\b(central time|cst|cdt)\b", lowered):
        return "America/Chicago"
    return None


def _task_title(sentence: str) -> str:
    text = re.sub(r"^(hi|hey|hello)[,! ]+", "", sentence.strip(), flags=re.I)
    text = re.sub(r"^(can|could|would|will) you\s+", "", text, flags=re.I)
    text = re.sub(r"^please\s+", "", text, flags=re.I)
    text = re.sub(r"\s+by\s+.*$", "", text, flags=re.I)
    return text[:120].strip().rstrip(".") or "Follow up"


# --------------------------------------------------------------------------
# Deterministic embeddings
# --------------------------------------------------------------------------
def embed(text: str, dim: int = 384) -> list[float]:
    """Hashed bag-of-words embedding.

    Not semantic in the way a trained model is, but deterministic and dependency
    free, which is what the local/dev path needs. The pgvector column and the
    recall pipeline are identical when a real embedding model is configured.
    """
    vector = [0.0] * dim
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [round(v / norm, 6) for v in vector]


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
