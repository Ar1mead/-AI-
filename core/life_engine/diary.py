"""Self-initiated diary writing (Stage D) -- pure decision logic.

A diary-writing inclination is one possible internal motivation source, NOT a
scheduled obligation. The individual chooses whether to create a writing
intention, what to write, and when to stop. Outcomes: save a private entry,
keep a temporary draft, discard it, or never begin. Diary content is a separate
private artifact and is NEVER automatically converted into general memory.

Design source: docs/design/motivation-and-life-engine-contract.md §(around 214).

This module holds only decision/state logic. It does not store diary content,
does not write CSD, is not connected to real data, and does not impose privacy
policy -- those are prerequisites for a later, separately-authorized step.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class DiaryError(ValueError):
    """Invalid diary decision input."""


# Outcomes the individual may choose.
OUTCOMES = frozenset({"not_begin", "draft", "saved", "discarded"})
# Inclination may come from these internal sources, never from a bare schedule.
INCLINATION_SOURCES = frozenset({
    "experience", "unresolved_thought", "memory", "interest",
    "affect", "reflection_desire",
})
# A bare timer is explicitly NOT a valid inclination source.
FORBIDDEN_TRIGGERS = frozenset({"daily_time", "schedule", "session_end", "report_request"})


def _text(value: Any, field: str, maximum: int = 2000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DiaryError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise DiaryError(f"{field} exceeds {maximum} characters")
    return value


@dataclass(frozen=True)
class WritingIntention:
    """A candidate intention to write -- not yet an activity, not a diary entry."""

    intention_id: str
    source: str
    reason: str
    based_on_state_version: int
    occurred_at: str

    def __post_init__(self) -> None:
        _text(self.intention_id, "intention_id", 256)
        if self.source not in INCLINATION_SOURCES:
            raise DiaryError("writing inclination must come from an internal source")
        _text(self.reason, "reason")
        if not isinstance(self.based_on_state_version, int) or isinstance(self.based_on_state_version, bool) or self.based_on_state_version < 0:
            raise DiaryError("based_on_state_version must be a non-negative integer")
        _text(self.occurred_at, "occurred_at", 100)

    def payload(self) -> dict[str, Any]:
        return {
            "intention_id": self.intention_id,
            "source": self.source,
            "reason": self.reason,
            "based_on_state_version": self.based_on_state_version,
            "occurred_at": self.occurred_at,
            "is_diary_entry": False,
            "auto_converts_to_memory": False,
        }


@dataclass(frozen=True)
class WritingOutcome:
    intention_id: str
    outcome: str
    reason: str
    has_private_content: bool
    converted_to_memory: bool = False

    def __post_init__(self) -> None:
        _text(self.intention_id, "intention_id", 256)
        if self.outcome not in OUTCOMES:
            raise DiaryError("unsupported writing outcome")
        _text(self.reason, "reason")
        if not isinstance(self.has_private_content, bool):
            raise DiaryError("has_private_content must be boolean")
        if not isinstance(self.converted_to_memory, bool):
            raise DiaryError("converted_to_memory must be boolean")

    def payload(self) -> dict[str, Any]:
        return {
            "intention_id": self.intention_id,
            "outcome": self.outcome,
            "reason": self.reason,
            "has_private_content": self.has_private_content,
            "converted_to_memory": self.converted_to_memory,
        }


def create_intention(
    intention_id: str,
    *,
    source: str,
    reason: str,
    based_on_state_version: int,
    occurred_at: str,
) -> WritingIntention:
    """Create a writing intention from an internal inclination.

    A bare schedule/time trigger is rejected: diary must not be created just
    because a daily time arrived or a session ended.
    """
    if source in FORBIDDEN_TRIGGERS:
        raise DiaryError("diary cannot be triggered solely by time or schedule")
    return WritingIntention(
        intention_id=intention_id, source=source, reason=reason,
        based_on_state_version=based_on_state_version, occurred_at=occurred_at,
    )


def decide_outcome(
    intention: WritingIntention,
    *,
    outcome: str,
    reason: str,
    has_private_content: bool,
) -> WritingOutcome:
    """Record the individual's chosen outcome. No automatic memory conversion."""
    if not isinstance(intention, WritingIntention):
        raise DiaryError("intention must be a WritingIntention")
    if outcome == "saved" and not has_private_content:
        raise DiaryError("a saved diary entry must have content")
    if has_private_content and outcome in {"not_begin", "discarded"}:
        # Content may have been drafted then discarded; that is allowed, but
        # it must not be presented as saved.
        pass
    return WritingOutcome(
        intention_id=intention.intention_id, outcome=outcome,
        reason=reason, has_private_content=has_private_content,
        converted_to_memory=False,
    )


def scheduled_wake_has_no_diary(
    wake_payload: Mapping[str, Any],
    intentions: Sequence[WritingIntention],
) -> bool:
    """Stage D test: a scheduled wake produces no diary unless an intention exists.

    A timer_probe wake alone never implies a diary. Only an explicit internally
    sourced intention can begin one.
    """
    if not isinstance(wake_payload, Mapping):
        raise DiaryError("wake_payload must be an object")
    if not isinstance(intentions, Sequence) or isinstance(intentions, (str, bytes)):
        raise DiaryError("intentions must be a sequence")
    if wake_payload.get("origin") != "timer_probe":
        return False
    return not any(isinstance(i, WritingIntention) for i in intentions)
