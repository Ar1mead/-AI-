"""Forgetting candidate evaluation (ADR 0005, stage 1: fade).

A low-value memory fades only when TWO signals hold together:
  - the model's importance weight is low; and
  - the memory has not been re-mentioned/used for a long time.

This module is a pure, deterministic evaluator. It does not delete anything,
does not mutstate CSD, and does not choose the duration thresholds -- those
must be supplied explicitly by a caller/reviewer, per ADR 0005. Stage 2
(physical erasure) is deliberately not implemented here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping


class ForgettingEvaluatorError(ValueError):
    """A forgetting input is malformed or missing a required signal."""


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ForgettingEvaluatorError(f"{field} must be a non-empty timestamp string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ForgettingEvaluatorError(f"{field} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ForgettingEvaluatorError(f"{field} must be timezone-aware")
    return parsed


@dataclass(frozen=True)
class SalienceSignals:
    """The two signals ADR 0005 requires before a memory may fade."""

    importance_weight: float
    last_referenced_at: str
    memory_kind: str = ""

    def __post_init__(self) -> None:
        if (
            not isinstance(self.importance_weight, (int, float))
            or isinstance(self.importance_weight, bool)
        ):
            raise ForgettingEvaluatorError("importance_weight must be a finite number")
        if self.importance_weight < 0.0 or self.importance_weight > 1.0:
            raise ForgettingEvaluatorError("importance_weight must be in [0, 1]")
        _parse_timestamp(self.last_referenced_at, "last_referenced_at")
        if not isinstance(self.memory_kind, str):
            raise ForgettingEvaluatorError("memory_kind must be a string")


@dataclass(frozen=True)
class ForgettingDecision:
    faded: bool
    reasons: tuple[str, ...]
    signals: SalienceSignals


def evaluate_fade(
    signals: SalienceSignals,
    *,
    now: str,
    importance_threshold: float,
    min_idle_days: float,
    protected_memory_ids: frozenset[str] = frozenset(),
    memory_id: str = "",
) -> ForgettingDecision:
    """Decide whether a memory should enter the fade stage.

    Both conditions must hold: weight <= threshold AND idle time >= min days.
    A memory in ``protected_memory_ids`` (e.g. a correction-chain member, per
    ADR 0005 boundary) is never faded. Fail closed on malformed thresholds.
    """
    if (
        not isinstance(importance_threshold, (int, float))
        or isinstance(importance_threshold, bool)
        or importance_threshold < 0.0
        or importance_threshold > 1.0
    ):
        raise ForgettingEvaluatorError("importance_threshold must be in [0, 1]")
    if (
        not isinstance(min_idle_days, (int, float))
        or isinstance(min_idle_days, bool)
        or min_idle_days < 0
    ):
        raise ForgettingEvaluatorError("min_idle_days must be non-negative")

    now_dt = _parse_timestamp(now, "now")
    last_dt = _parse_timestamp(signals.last_referenced_at, "last_referenced_at")
    idle_days = (now_dt - last_dt).total_seconds() / 86400.0

    reasons: list[str] = []
    low_weight = signals.importance_weight <= importance_threshold
    idle_enough = idle_days >= min_idle_days
    protected = memory_id in protected_memory_ids

    if protected:
        reasons.append("protected memory")
    if not low_weight:
        reasons.append("importance above threshold")
    if not idle_enough:
        reasons.append("recently referenced")

    faded = low_weight and idle_enough and not protected
    return ForgettingDecision(
        faded=faded,
        reasons=tuple(reasons),
        signals=signals,
    )


def signals_from_mapping(value: Mapping[str, Any]) -> SalienceSignals:
    """Build SalienceSignals from a stored memory record, failing closed."""
    if not isinstance(value, Mapping):
        raise ForgettingEvaluatorError("memory record must be an object")
    return SalienceSignals(
        importance_weight=value.get("importance_weight"),
        last_referenced_at=value.get("last_referenced_at"),
        memory_kind=str(value.get("memory_kind", "")),
    )
