"""Wake opportunities, separate from activity selection (Stage D).

A wake opportunity is only a CHANCE to consider acting. It is not an activity,
not a task, and not a diary entry. The individual may wake and choose no-op.
Whether to wake is derived from persisted state (unresolved signals/goals),
not a fixed recurring schedule -- a timer probe with nothing worth attending
to yields a wake opportunity whose recommended disposition is no_op.

This is pure, provider-neutral logic. It never mutates CSD, never executes an
activity, and never writes a diary. A deliberator still owns the final choice;
these are just the facts and the default it should consider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class WakeError(ValueError):
    """Malformed wake input."""


# Origins trace WHERE the opportunity came from; they do not grant authority.
WAKE_ORIGINS = frozenset({"timer_probe", "internal_impulse", "external_event"})
# Signals/goals that can make a wake worth acting on.
ACTIONABLE_SIGNAL_KINDS = frozenset({"need", "curiosity", "affect"})
ACTIONABLE_GOAL_STATUSES = frozenset({"candidate", "active", "paused"})


@dataclass(frozen=True)
class WakeOpportunity:
    origin: str
    occurred_at: str
    state_version: int
    has_actionable_state: bool
    actionable_signal_ids: tuple[str, ...]
    actionable_goal_ids: tuple[str, ...]
    reason: str

    def __post_init__(self) -> None:
        if self.origin not in WAKE_ORIGINS:
            raise WakeError("unsupported wake origin")
        if not isinstance(self.occurred_at, str) or not self.occurred_at.strip():
            raise WakeError("occurred_at must be a non-empty timestamp")
        if not isinstance(self.state_version, int) or isinstance(self.state_version, bool) or self.state_version < 0:
            raise WakeError("state_version must be a non-negative integer")

    def payload(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "occurred_at": self.occurred_at,
            "state_version": self.state_version,
            "has_actionable_state": self.has_actionable_state,
            "actionable_signal_ids": list(self.actionable_signal_ids),
            "actionable_goal_ids": list(self.actionable_goal_ids),
            "reason": self.reason,
            "is_activity": False,
            "is_diary_entry": False,
        }


def _signal_id(signal: Mapping[str, Any]) -> str:
    value = signal.get("signal_id")
    return str(value) if value is not None else ""


def _goal_id(goal: Mapping[str, Any]) -> str:
    value = goal.get("goal_id")
    return str(value) if value is not None else ""


def create_wake_opportunity(
    snapshot: Mapping[str, Any],
    *,
    origin: str,
    occurred_at: str,
) -> WakeOpportunity:
    """Create a wake opportunity from a persisted LifeSnapshot.

    "Actionable" means there is an unresolved need/curiosity/affect signal, or
    a goal in a non-terminal state. A missing/empty snapshot means nothing
    needs attention: the wake is valid but recommends no action.
    """
    if not isinstance(snapshot, Mapping):
        raise WakeError("snapshot must be an object")
    if origin not in WAKE_ORIGINS:
        raise WakeError("unsupported wake origin")
    if not isinstance(occurred_at, str) or not occurred_at.strip():
        raise WakeError("occurred_at must be non-empty")

    state_version = snapshot.get("state_version", 0)
    if not isinstance(state_version, int) or isinstance(state_version, bool) or state_version < 0:
        raise WakeError("snapshot.state_version must be a non-negative integer")

    signals = snapshot.get("signals", ())
    goals = snapshot.get("goals", ())
    if not isinstance(signals, Sequence) or isinstance(signals, (str, bytes)):
        raise WakeError("snapshot.signals must be a sequence")
    if not isinstance(goals, Sequence) or isinstance(goals, (str, bytes)):
        raise WakeError("snapshot.goals must be a sequence")

    actionable_signals: list[str] = []
    for signal in signals:
        if not isinstance(signal, Mapping):
            raise WakeError("each signal must be an object")
        # LifeSnapshot signals use active: bool; raw CSD records use
        # status: "active". Accept both so the gate works at either boundary.
        is_active = bool(signal.get("active")) or signal.get("status") == "active"
        if signal.get("kind") in ACTIONABLE_SIGNAL_KINDS and is_active:
            sid = _signal_id(signal)
            if sid:
                actionable_signals.append(sid)

    actionable_goals: list[str] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            raise WakeError("each goal must be an object")
        if goal.get("status") in ACTIONABLE_GOAL_STATUSES:
            gid = _goal_id(goal)
            if gid:
                actionable_goals.append(gid)

    has_actionable = bool(actionable_signals or actionable_goals)
    reason = (
        "persisted state has unresolved signals or goals worth considering"
        if has_actionable
        else "timer probe with nothing actionable; no-op is the expected outcome"
    )
    return WakeOpportunity(
        origin=origin, occurred_at=occurred_at, state_version=state_version,
        has_actionable_state=has_actionable,
        actionable_signal_ids=tuple(actionable_signals),
        actionable_goal_ids=tuple(actionable_goals),
        reason=reason,
    )


def default_disposition(opportunity: WakeOpportunity) -> str:
    """The safe default a deliberator may adopt; it is advice, not a decision.

    Even with actionable state, the default is still no-op: acting requires an
    explicit, validated proposal. This guarantees a wake can always produce
    no activity and no diary entry.
    """
    if not isinstance(opportunity, WakeOpportunity):
        raise WakeError("opportunity must be a WakeOpportunity")
    return "no_op"
