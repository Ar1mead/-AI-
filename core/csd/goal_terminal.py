"""Goal terminal & revision transitions (Stage C), pure logic.

Goals already support candidate creation, activation, and pause/resume in
goals.py. status.md records four transitions as unimplemented:
satisfied / abandoned / superseded / revision. This module supplies their
deterministic transition logic without touching CSD storage.

Design rules:
- every transition produces a NEW version; prior versions are preserved by the
  caller (goals.goal_versions already keeps history);
- terminal states (satisfied/abandoned/superseded) cannot be revised further;
- revision requires an explicit reason and a new statement/scope;
- superseded must point at a real successor goal id;
- no transition starts an activity or grants a capability (internal state only).

The model/provider only proposes; a future CSD-owned event calls this under
authority. Fail closed on malformed input.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence


class GoalTransitionError(ValueError):
    """A goal terminal transition is invalid."""


STATUS_CANDIDATE = "candidate"
STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_SATISFIED = "satisfied"
STATUS_ABANDONED = "abandoned"
STATUS_SUPERSEDED = "superseded"
TERMINAL = frozenset({STATUS_SATISFIED, STATUS_ABANDONED, STATUS_SUPERSEDED})
NON_TERMINAL = frozenset({STATUS_CANDIDATE, STATUS_ACTIVE, STATUS_PAUSED})
ACTIONS = frozenset({"satisfied", "abandoned", "superseded", "revision"})


def _text(value: Any, field: str, maximum: int = 2000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GoalTransitionError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise GoalTransitionError(f"{field} exceeds {maximum} characters")
    return value


@dataclass(frozen=True)
class GoalState:
    goal_id: str
    version: int
    status: str
    statement: str
    scope: str
    criterion: str
    origin_refs: tuple[str, ...]
    revision_of: int | None
    reason: str
    successor_goal_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.goal_id, "goal_id", 256)
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise GoalTransitionError("version must be a positive integer")
        if self.status not in NON_TERMINAL | TERMINAL:
            raise GoalTransitionError("unsupported status")
        _text(self.statement, "statement")
        _text(self.scope, "scope")
        _text(self.criterion, "criterion")
        _text(self.reason, "reason")
        for ref in self.origin_refs:
            if not isinstance(ref, str) or not ref.strip():
                raise GoalTransitionError("origin_refs must be non-empty strings")

    def payload(self) -> dict[str, Any]:
        return {
            "goal_id": self.goal_id,
            "version": self.version,
            "status": self.status,
            "statement": self.statement,
            "scope": self.scope,
            "criterion": self.criterion,
            "origin_refs": list(self.origin_refs),
            "revision_of": self.revision_of,
            "reason": self.reason,
            "successor_goal_id": self.successor_goal_id,
        }


@dataclass(frozen=True)
class GoalTransition:
    action: str
    reason: str
    statement: str | None = None
    scope: str | None = None
    successor_goal_id: str | None = None

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise GoalTransitionError("unsupported transition action")
        _text(self.reason, "reason")
        if self.statement is not None:
            _text(self.statement, "statement")
        if self.scope is not None:
            _text(self.scope, "scope")
        if self.successor_goal_id is not None:
            _text(self.successor_goal_id, "successor_goal_id", 256)


def apply_goal_transition(
    current: GoalState,
    transition: GoalTransition,
    *,
    next_version: int,
) -> GoalState:
    """Compute the next goal version. Pure; never mutates ``current``.

    Terminal states are final. Revision requires a changed statement or scope.
    Superseded requires a successor id. No activity/capability side effects.
    """
    if not isinstance(current, GoalState):
        raise GoalTransitionError("current must be a GoalState")
    if not isinstance(next_version, int) or isinstance(next_version, bool) or next_version <= current.version:
        raise GoalTransitionError("next_version must exceed current version")
    if current.status in TERMINAL:
        raise GoalTransitionError("terminal goals cannot transition further")

    if transition.action == "revision":
        if transition.statement is None and transition.scope is None:
            raise GoalTransitionError("revision requires a new statement or scope")
        return replace(
            current,
            version=next_version,
            statement=transition.statement or current.statement,
            scope=transition.scope or current.scope,
            revision_of=current.version,
            reason=transition.reason,
        )

    if transition.action == "superseded":
        if not transition.successor_goal_id:
            raise GoalTransitionError("superseded requires a successor_goal_id")
        return replace(
            current, version=next_version, status=STATUS_SUPERSEDED,
            successor_goal_id=transition.successor_goal_id,
            revision_of=current.version, reason=transition.reason,
        )

    status = STATUS_SATISFIED if transition.action == "satisfied" else STATUS_ABANDONED
    return replace(
        current, version=next_version, status=status,
        revision_of=current.version, reason=transition.reason,
    )


def terminal_lineage(
    history: Sequence[GoalState], *, goal_id: str, version: int | None = None
) -> list[GoalState]:
    """Return the version chain for a goal, oldest first.

    ``revision_of`` stores the previous version number (goal_id is stable
    across versions). If ``version`` is omitted, the highest version present
    is used. Missing goals/versions return empty; cycles fail closed.
    """
    versions = [g for g in history if g.goal_id == goal_id]
    if not versions:
        return []
    by_version = {g.version: g for g in versions}
    if version is None:
        version = max(by_version)
    chain: list[GoalState] = []
    seen: set[int] = set()
    cursor: int | None = version
    while cursor is not None:
        if cursor in seen:
            raise GoalTransitionError("cyclic goal lineage")
        seen.add(cursor)
        goal = by_version.get(cursor)
        if goal is None:
            return []
        chain.append(goal)
        cursor = goal.revision_of
    chain.reverse()
    return chain
