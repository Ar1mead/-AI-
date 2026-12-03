"""Evidence-sufficiency gate for preference/goal promotion (Stage C).

Stage C exit tests require: "repeated observations do not automatically become
preferences or goals". This module is that gate -- a pure, deterministic judge
over observation evidence, deciding whether a candidate may be PROPOSED as a
stable preference/goal, or must remain tentative / be rejected.

Design sources:
- Stage C in docs/architecture/individual-runtime-model.md
- cross-episode evidence contract (XEP-06: two claims from the same source
  event are NOT two independent episodes; XEP-09: one ambiguous observation
  must not become a stable preference; XEP-11: direct correction triggers review)
- motivation signal lifecycle (one-off / same-encounter claims don't mature interest)

It never writes state and never accepts anything -- it only classifies evidence
sufficiency. A future CSD-owned proposal path calls it under authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class EvidenceSufficiencyError(ValueError):
    """Malformed evidence input."""


TENTATIVE_ONLY = "tentative_only"
PROPOSE_OK = "propose_ok"
INSUFFICIENT = "insufficient"
CORRECTION_REVIEW = "correction_review"

# Minimum independent encounters before a stable preference/goal may be proposed.
STABLE_THRESHOLD = 2


@dataclass(frozen=True)
class Observation:
    encounter_id: str
    event_id: str
    is_direct_statement: bool = False
    is_correction: bool = False
    confidence: float = 0.5
    context: str = ""

    def __post_init__(self) -> None:
        for name, value in (("encounter_id", self.encounter_id), ("event_id", self.event_id)):
            if not isinstance(value, str) or not value.strip():
                raise EvidenceSufficiencyError(f"{name} must be a non-empty string")
        if not isinstance(self.confidence, (int, float)) or isinstance(self.confidence, bool):
            raise EvidenceSufficiencyError("confidence must be a number")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise EvidenceSufficiencyError("confidence must be in [0, 1]")


@dataclass(frozen=True)
class SufficiencyVerdict:
    decision: str
    independent_encounters: int
    reason: str
    evidence_ids: tuple[str, ...]

    def payload(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "independent_encounters": self.independent_encounters,
            "reason": self.reason,
            "evidence_ids": list(self.evidence_ids),
        }


def judge_sufficiency(
    observations: Sequence[Observation],
) -> SufficiencyVerdict:
    """Judge whether observations are sufficient to propose a stable claim.

    Rules:
    - a DIRECT CORRECTION always yields CORRECTION_REVIEW -- it must trigger
      review of current interpretations and is never averaged away;
    - independent encounters are counted by distinct encounter_id (multiple
      event_ids in one encounter do NOT count twice, per XEP-06);
    - >= STABLE_THRESHOLD independent encounters with at least one direct
      statement -> PROPOSE_OK;
    - a single ambiguous (non-direct, low-confidence) observation ->
      TENTATIVE_ONLY (recorded but not promoted);
    - otherwise -> INSUFFICIENT (not enough, or no evidence at all).
    """
    if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)):
        raise EvidenceSufficiencyError("observations must be a sequence")
    for obs in observations:
        if not isinstance(obs, Observation):
            raise EvidenceSufficiencyError("each observation must be an Observation")

    if any(o.is_correction for o in observations):
        correction_events = tuple(o.event_id for o in observations if o.is_correction)
        return SufficiencyVerdict(
            CORRECTION_REVIEW, len({o.encounter_id for o in observations}),
            "direct correction must trigger review of the current interpretation",
            correction_events,
        )

    if not observations:
        return SufficiencyVerdict(INSUFFICIENT, 0, "no evidence", ())

    encounters = {o.encounter_id for o in observations}
    count = len(encounters)
    has_direct = any(o.is_direct_statement for o in observations)
    event_ids = tuple(dict.fromkeys(o.event_id for o in observations))

    if count >= STABLE_THRESHOLD and has_direct:
        return SufficiencyVerdict(
            PROPOSE_OK, count,
            "multiple independent encounters with a direct statement",
            event_ids,
        )

    # One encounter (even with several event ids, per XEP-06) is a single
    # episode: it can be recorded tentatively but never promoted to stable.
    if count == 1:
        return SufficiencyVerdict(
            TENTATIVE_ONLY, count,
            "a single encounter (however many events) cannot become a stable claim",
            event_ids,
        )

    return SufficiencyVerdict(
        INSUFFICIENT, count,
        "evidence does not meet the independent-encounter threshold",
        event_ids,
    )


def from_records(records: Sequence[Mapping[str, Any]]) -> list[Observation]:
    """Build Observations from plain evidence records (fail closed)."""
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes)):
        raise EvidenceSufficiencyError("records must be a sequence")
    result = []
    for record in records:
        if not isinstance(record, Mapping):
            raise EvidenceSufficiencyError("each record must be an object")
        result.append(Observation(
            encounter_id=str(record.get("encounter_id", "")),
            event_id=str(record.get("event_id", "")),
            is_direct_statement=bool(record.get("is_direct_statement", False)),
            is_correction=bool(record.get("is_correction", False)),
            confidence=record.get("confidence", 0.5),
            context=str(record.get("context", "")),
        ))
    return result
