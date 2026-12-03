"""Preference / self-model state reducer (Stage C, provider-neutral core logic).

The CSD reducer -- not the model -- owns accepted preference state transitions.
This module is the pure, deterministic reducer: given an accepted version and
a proposed revision, it computes the next state or rejects the transition.

Design source: docs/design/cross-episode-evidence-and-preference-revision-contract.md
- versioned propose/strengthen/weaken/narrow/broaden/retire
- every prior version preserved; revision_of links the lineage
- counter-evidence stays visible; never averaged away
- one ambiguous event cannot create a stable preference
- direct correction by the person forces review, not averaging
- user preference and AI interest owners are never conflated

This module does NOT write CSD, does NOT accept proposals, and does NOT touch
authority. It only computes state transitions; a future CSD-owned event will
call it under authority. Fail closed on malformed input.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence


class PreferenceStateError(ValueError):
    """A preference state transition is invalid."""


OWNERS = frozenset({"user_preference", "ai_interest"})
ACTIONS = frozenset({
    "propose", "strengthen", "weaken", "narrow", "broaden", "retire",
})
STATUS_ACTIVE = "active"
STATUS_RETIRED = "retired"

# Domains mirror the reviewed non-sensitive domain whitelist from
# cross_episode_proposals. Declared inline to avoid a circular import: that
# module imports accepted_claim_references -> cognitive -> preference mixin.
USER_PREFERENCE_DOMAINS = frozenset({
    "communication_style", "creative_preferences", "dining_environment",
    "environment_preferences", "interaction_preferences", "media_preferences",
    "workflow_preferences",
})
AI_INTEREST_DOMAINS = frozenset({
    "creative_topics", "learning_topics", "research_topics", "technical_topics",
})

DOMAIN_BY_OWNER = {
    "user_preference": frozenset(USER_PREFERENCE_DOMAINS),
    "ai_interest": frozenset(AI_INTEREST_DOMAINS),
}


def _text(value: Any, field: str, maximum: int = 1000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PreferenceStateError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise PreferenceStateError(f"{field} exceeds {maximum} characters")
    return value


def _ref_list(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise PreferenceStateError(f"{field} must be a list")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PreferenceStateError(f"{field} items must be non-empty strings")
        result.append(item)
    return tuple(result)


@dataclass(frozen=True)
class PreferenceState:
    state_id: str
    owner: str
    domain: str
    statement: str
    scope: str
    confidence: float
    status: str
    version: int
    revision_of: str | None
    support_refs: tuple[str, ...]
    counter_refs: tuple[str, ...]
    independent_source_count: int
    reason: str

    def __post_init__(self) -> None:
        _text(self.state_id, "state_id", 256)
        if self.owner not in OWNERS:
            raise PreferenceStateError("unsupported owner")
        if self.domain not in DOMAIN_BY_OWNER[self.owner]:
            raise PreferenceStateError("domain not allowed for owner")
        _text(self.statement, "statement")
        _text(self.scope, "scope", 2000)
        if not isinstance(self.confidence, (int, float)) or isinstance(self.confidence, bool):
            raise PreferenceStateError("confidence must be a number")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise PreferenceStateError("confidence must be in [0, 1]")
        if self.status not in {STATUS_ACTIVE, STATUS_RETIRED}:
            raise PreferenceStateError("unsupported status")
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise PreferenceStateError("version must be a positive integer")
        if not isinstance(self.independent_source_count, int) or isinstance(self.independent_source_count, bool) or self.independent_source_count < 0:
            raise PreferenceStateError("independent_source_count must be non-negative")
        _text(self.reason, "reason", 2000)

    def payload(self) -> dict[str, Any]:
        return {
            "state_id": self.state_id,
            "owner": self.owner,
            "domain": self.domain,
            "statement": self.statement,
            "scope": self.scope,
            "confidence": self.confidence,
            "status": self.status,
            "version": self.version,
            "revision_of": self.revision_of,
            "support_refs": list(self.support_refs),
            "counter_refs": list(self.counter_refs),
            "independent_source_count": self.independent_source_count,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class PreferenceRevision:
    action: str
    state_id: str
    reason: str
    statement: str | None = None
    scope: str | None = None
    confidence_delta: float = 0.0
    new_support_refs: tuple[str, ...] = ()
    new_counter_refs: tuple[str, ...] = ()
    independent_source_count: int | None = None
    direct_correction: bool = False

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise PreferenceStateError("unsupported revision action")
        _text(self.state_id, "state_id", 256)
        _text(self.reason, "reason", 2000)
        if not isinstance(self.confidence_delta, (int, float)) or isinstance(self.confidence_delta, bool):
            raise PreferenceStateError("confidence_delta must be a number")
        if not -1.0 <= float(self.confidence_delta) <= 1.0:
            raise PreferenceStateError("confidence_delta must be in [-1, 1]")
        if self.statement is not None:
            _text(self.statement, "statement")
        if self.scope is not None:
            _text(self.scope, "scope", 2000)
        if self.independent_source_count is not None and (
            not isinstance(self.independent_source_count, int)
            or isinstance(self.independent_source_count, bool)
            or self.independent_source_count < 0
        ):
            raise PreferenceStateError("independent_source_count must be non-negative")
        _ref_list(self.new_support_refs, "new_support_refs")
        _ref_list(self.new_counter_refs, "new_counter_refs")


def propose_initial(
    *,
    state_id: str,
    owner: str,
    domain: str,
    statement: str,
    scope: str,
    confidence: float,
    support_refs: Sequence[str],
    counter_refs: Sequence[str],
    independent_source_count: int,
    reason: str,
    tentative: bool = True,
) -> PreferenceState:
    """Create a version-1 preference state.

    Guardrail: a tentative candidate from a single ambiguous event stays low
    confidence and cannot be marked stable. Counter-evidence is preserved.
    """
    if tentative and independent_source_count < 2:
        confidence = min(float(confidence), 0.4)
    state = PreferenceState(
        state_id=state_id, owner=owner, domain=domain, statement=statement,
        scope=scope, confidence=float(confidence), status=STATUS_ACTIVE,
        version=1, revision_of=None,
        support_refs=_ref_list(support_refs, "support_refs"),
        counter_refs=_ref_list(counter_refs, "counter_refs"),
        independent_source_count=independent_source_count, reason=reason,
    )
    if tentative and independent_source_count < 2 and state.confidence > 0.4:
        raise PreferenceStateError("single-source tentative preference cannot be stable")
    return state


def apply_revision(
    current: PreferenceState,
    revision: PreferenceRevision,
    *,
    next_state_id: str,
) -> PreferenceState:
    """Compute the next version from an accepted revision. Pure; no writes.

    The returned state links to ``current`` via revision_of and keeps all
    evidence (old + new support AND counter). The caller keeps every prior
    version; this function never mutates ``current``.
    """
    if not isinstance(current, PreferenceState):
        raise PreferenceStateError("current must be a PreferenceState")
    if revision.state_id != current.state_id:
        raise PreferenceStateError("revision targets a different state")
    if current.status == STATUS_RETIRED:
        raise PreferenceStateError("cannot revise a retired preference")
    _text(next_state_id, "next_state_id", 256)

    if revision.action == "propose":
        raise PreferenceStateError("use propose_initial for new preferences")

    if revision.action == "retire":
        return replace(
            current,
            state_id=next_state_id,
            version=current.version + 1,
            revision_of=current.state_id,
            status=STATUS_RETIRED,
            reason=revision.reason,
        )

    # A direct correction forces a bounded confidence drop and preserves the
    # new counter-evidence; it is never averaged away.
    delta = float(revision.confidence_delta)
    if revision.direct_correction:
        delta = min(delta, -0.2)

    new_confidence = min(1.0, max(0.0, current.confidence + delta))

    # Counters cannot replace earlier evidence; they accumulate. Normalize
    # ref containers here (callers may pass lists) before concatenating.
    new_support = _ref_list(revision.new_support_refs, "new_support_refs")
    new_counter = _ref_list(revision.new_counter_refs, "new_counter_refs")
    support = tuple(dict.fromkeys(current.support_refs + new_support))
    counter = tuple(dict.fromkeys(current.counter_refs + new_counter))
    new_count = (
        revision.independent_source_count
        if revision.independent_source_count is not None
        else current.independent_source_count
    )

    # Strengthen requires genuinely independent, comparable evidence.
    if revision.action == "strengthen":
        if revision.direct_correction:
            raise PreferenceStateError("cannot strengthen on a direct correction")
        if not revision.new_support_refs or new_count <= current.independent_source_count:
            raise PreferenceStateError("strengthen needs new independent support")

    if revision.action in {"narrow", "broaden"} and revision.scope is None:
        raise PreferenceStateError(f"{revision.action} requires a new scope")

    if revision.action == "weaken" and not revision.new_counter_refs and not revision.direct_correction and delta >= 0:
        raise PreferenceStateError("weaken needs counter-evidence or a negative delta")

    statement = revision.statement if revision.statement is not None else current.statement
    scope = revision.scope if revision.scope is not None else current.scope

    return replace(
        current,
        state_id=next_state_id,
        statement=statement,
        scope=scope,
        confidence=new_confidence,
        version=current.version + 1,
        revision_of=current.state_id,
        support_refs=support,
        counter_refs=counter,
        independent_source_count=new_count,
        reason=revision.reason,
    )


def lineage(history: Sequence[PreferenceState], *, state_id: str) -> list[PreferenceState]:
    """Return the version chain ending at ``state_id``, oldest first.

    Follows revision_of links within the supplied history. Unknown ids return
    an empty list. A cycle is rejected (fail closed).
    """
    by_id = {s.state_id: s for s in history}
    chain: list[PreferenceState] = []
    seen: set[str] = set()
    cursor: str | None = state_id
    while cursor is not None:
        if cursor in seen:
            raise PreferenceStateError("cyclic preference lineage")
        seen.add(cursor)
        state = by_id.get(cursor)
        if state is None:
            return []
        chain.append(state)
        cursor = state.revision_of
    chain.reverse()
    return chain
