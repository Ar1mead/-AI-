"""Replaceable lifecycle policy (ADR 0006, 0007).

The CSD core owns authority and immutability. *Policy* -- what counts as
trivial, how long before erasure, how memories are grouped by topic -- lives
behind a replaceable interface so it can change without touching core storage
or recovery code.

Default values encode the owner's decisions:
- erasure idle gate: six months (180 days);
- grouping is organisational only: all originals are retained (ADR 0006).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

from .forgetting import SalienceSignals, evaluate_fade

ERASURE_IDLE_DAYS = 180  # ADR 0007: six months


class LifecyclePolicyError(ValueError):
    """A lifecycle policy input or configuration is invalid."""


class LifecyclePolicy(Protocol):
    """Replaceable policy surface for memory lifecycle decisions."""

    def should_fade(
        self,
        signals: SalienceSignals,
        *,
        now: str,
        protected_memory_ids: frozenset[str] = frozenset(),
        memory_id: str = "",
    ) -> bool: ...

    def erasure_idle_days(self) -> float: ...

    def topic_of(self, memory: Mapping[str, Any]) -> str | None: ...


@dataclass(frozen=True)
class DefaultLifecyclePolicy:
    """Owner-approved default policy. All thresholds are explicit and replaceable."""

    importance_threshold: float = 0.3
    erasure_idle_days_value: float = ERASURE_IDLE_DAYS

    def __post_init__(self) -> None:
        if (
            not isinstance(self.importance_threshold, (int, float))
            or isinstance(self.importance_threshold, bool)
            or not 0.0 <= self.importance_threshold <= 1.0
        ):
            raise LifecyclePolicyError("importance_threshold must be in [0, 1]")
        if (
            not isinstance(self.erasure_idle_days_value, (int, float))
            or isinstance(self.erasure_idle_days_value, bool)
            or self.erasure_idle_days_value < 0
        ):
            raise LifecyclePolicyError("erasure_idle_days must be non-negative")

    def should_fade(
        self,
        signals: SalienceSignals,
        *,
        now: str,
        protected_memory_ids: frozenset[str] = frozenset(),
        memory_id: str = "",
    ) -> bool:
        return evaluate_fade(
            signals,
            now=now,
            importance_threshold=self.importance_threshold,
            min_idle_days=self.erasure_idle_days_value,
            protected_memory_ids=protected_memory_ids,
            memory_id=memory_id,
        ).faded

    def erasure_idle_days(self) -> float:
        return self.erasure_idle_days_value

    def topic_of(self, memory: Mapping[str, Any]) -> str | None:
        """Read the optional topic tag; never invent one from content."""
        if not isinstance(memory, Mapping):
            return None
        topic = memory.get("topic")
        return topic if isinstance(topic, str) and topic.strip() else None


def group_by_topic(
    memories: Sequence[Mapping[str, Any]],
    policy: LifecyclePolicy,
    *,
    classifier: Any = None,
    text_builder: Any = None,
) -> dict[str, list[dict[str, Any]]]:
    """Group memories by topic, keeping EVERY original.

    Organisational only (ADR 0006): no claim is compressed or dropped. Memories
    without a topic are placed under the empty-string key.

    If ``classifier`` is supplied, memories without an explicit topic are
    classified by it (see topic_classifier). Classification failures propagate
    so callers can decide to fall back; nothing is silently invented. Without a
    classifier this is the original explicit-tag-only behaviour.
    """
    from .topic_classifier import classify_memory_topic

    groups: dict[str, list[dict[str, Any]]] = {}

    def default_text(memory: Mapping[str, Any]) -> str:
        parts: list[str] = []
        content = memory.get("content")
        if isinstance(content, str):
            parts.append(content)
        claims = memory.get("claims")
        if isinstance(claims, list):
            for claim in claims:
                if isinstance(claim, Mapping) and isinstance(claim.get("text"), str):
                    parts.append(claim["text"])
        return "\n".join(parts)

    build_text = text_builder or default_text
    for memory in memories:
        if not isinstance(memory, Mapping):
            raise LifecyclePolicyError("memory records must be objects")
        if classifier is not None:
            topic = classify_memory_topic(
                memory, provider=classifier, text_builder=build_text
            ) or ""
        else:
            topic = policy.topic_of(memory) or ""
        groups.setdefault(topic, []).append(dict(memory))
    return groups


def apply_forgetting(
    memories: Sequence[Mapping[str, Any]],
    *,
    now: str,
    policy: LifecyclePolicy | None = None,
    protected_memory_ids: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split memories into (ordinary-visible, faded).

    ADR 0005 stage 1 (fade): a memory with BOTH low importance weight and a
    long idle period becomes low-accessibility -- it is removed from ordinary
    context selection but is NOT deleted and NOT altered. The caller may still
    retrieve faded memories through explicit historical queries.

    Backward compatibility: a memory without the salience signals is kept as
    ordinary-visible (never faded). This fails safe -- old records cannot be
    silently suppressed just because a new policy exists. Protected memories
    (e.g. correction-chain members) are also never faded.

    Returns shallow copies; inputs are never mutated.
    """
    from .forgetting import ForgettingEvaluatorError, signals_from_mapping

    effective = policy if policy is not None else DefaultLifecyclePolicy()
    visible: list[dict[str, Any]] = []
    faded: list[dict[str, Any]] = []
    for memory in memories:
        if not isinstance(memory, Mapping):
            raise LifecyclePolicyError("memory records must be objects")
        record = dict(memory)
        has_signals = (
            "importance_weight" in memory and "last_referenced_at" in memory
        )
        if not has_signals:
            visible.append(record)
            continue
        try:
            signals = signals_from_mapping(memory)
        except ForgettingEvaluatorError:
            # Malformed signals must not silently hide a memory. Fail safe:
            # keep it visible and let the caller inspect/report the problem.
            visible.append(record)
            continue
        should_fade = effective.should_fade(
            signals,
            now=now,
            protected_memory_ids=protected_memory_ids,
            memory_id=str(record.get("memory_id", "")),
        )
        if should_fade:
            faded.append(record)
        else:
            visible.append(record)
    return visible, faded
