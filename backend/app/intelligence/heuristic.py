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
    r"\b(meet|meeting|call|sync|catch up|chat|discuss|huddle|jump on a call|availability|"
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
FINANCE_RE = re.compile(r"(\$|usd|eur|invoice|payment|wire|budget|contract)", re.I)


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


@dataclass
class TaskSignal:
    title: str
    owner: str  # "user" | "other"
    due_at: datetime | None
    confidence: float
    evidence: str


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
                }
                for t in self.tasks
            ],
            "decision": self.decision,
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
) -> Analysis:
    text = f"{subject or ''}. {body}".strip()
    lowered = text.lower()
    sentences = [s.strip() for s in SENTENCE_SPLIT.split(text) if s.strip()]
    rationale: list[str] = []

    # ---- intent ---------------------------------------------------------
    confidence = 0.5
    intent = C.INTENT_FYI

    meeting_evidence = ""
    for sentence in sentences:
        if MEETING_RE.search(sentence):
            meeting_evidence = sentence
            break

    promise_sentences = [s for s in sentences if _promise_re(direction).search(s)]
    request_sentences = [s for s in sentences if REQUEST_RE.search(s)]

    if meeting_evidence:
        intent = C.INTENT_MEETING_REQUEST
        confidence = 0.88
        rationale.append("Meeting language detected with a scheduling signal.")
    elif request_sentences:
        intent = C.INTENT_TASK_ASSIGNMENT
        confidence = 0.72
        rationale.append("Addressed to the user as a request.")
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
    urgency = "high" if URGENT_RE.search(lowered) else "normal"
    if FINANCE_RE.search(lowered):
        urgency = "high" if urgency == "high" else "normal"
    requires_response = bool(QUESTION_RE.search(text)) and intent in (
        C.INTENT_QUESTION,
        C.INTENT_MEETING_REQUEST,
        C.INTENT_TASK_ASSIGNMENT,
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
        if intent == C.INTENT_MEETING_REQUEST and MEETING_RE.search(sentence):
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
    if intent == C.INTENT_MEETING_REQUEST or (meeting_evidence and intent != C.INTENT_FYI):
        window = parse_window(text, now, timezone)
        purpose = _meeting_purpose(subject, body)
        meeting = MeetingSignal(
            purpose=purpose,
            title=_title_from_purpose(purpose),
            window=window,
            duration_minutes=detect_duration_minutes(text),
            ambiguous=window is None or window.confidence < 0.6,
            evidence=(meeting_evidence or text)[:300],
        )

    # ---- tasks ----------------------------------------------------------
    tasks: list[TaskSignal] = []
    if intent == C.INTENT_TASK_ASSIGNMENT:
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
