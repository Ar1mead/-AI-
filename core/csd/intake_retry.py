"""One-shot, feedback-driven retry for rejected intake decisions (ADR 0009).

Owner's design (2026-12-02): when CSD rejects a model's intake decision, hand
the original content + the specific rejection reason back to the model for ONE
retry. If it still fails, do not loop -- record a structured failure with a
root-cause category so the pattern can be diagnosed ("why does it keep being
wrong?").

This module is advisory only. It never writes CSD state and never accepts a
memory. It only re-asks the model and classifies the failure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .memory_intake import (
    IntakeProvider,
    MemoryIntakeDecision,
    MemoryIntakeError,
)


FAILURE_CATEGORIES = frozenset({
    "quote_mismatch",        # claimed text != real source span
    "missing_observation",   # cited event does not exist
    "wrong_evidence_type",   # cited event is not an observation
    "locator_out_of_bounds", # text span beyond source length
    "revision_target_missing", # revises points at a non-accepted claim
    "revision_digest_mismatch", # revises digest does not match
    "inference_ref_error",   # inference cites a missing/non-source claim
    "format_error",          # model output failed local validation
    "unknown",               # unrecognised reason -- kept verbatim
})


def classify_rejection(reason: str) -> str:
    """Map a CSD rejection reason to a stable root-cause category.

    Uses the actual reason strings emitted by cognitive.py. Unknown reasons
    map to "unknown" and keep their original text in the failure record.
    """
    if not isinstance(reason, str) or not reason.strip():
        return "unknown"
    text = reason.casefold()
    if "quoted text does not match" in text or "must equal its quoted span" in text:
        return "quote_mismatch"
    if "referenced observation is unavailable" in text or "observation is unavailable" in text:
        return "missing_observation"
    if "not an observation event" in text or "requires text evidence" in text:
        return "wrong_evidence_type"
    if "text locator is out of bounds" in text or "out of bounds" in text:
        return "locator_out_of_bounds"
    if "target claim is not accepted in history" in text or "lacks revises link" in text:
        return "revision_target_missing"
    if "claim digest mismatch" in text:
        return "revision_digest_mismatch"
    if "inference references missing claim" in text or "may derive only from" in text:
        return "inference_ref_error"
    if (
        "format" in text or "unsupported fields" in text or "must be" in text
        or "not valid json" in text or "no json" in text
    ):
        return "format_error"
    return "unknown"


@dataclass(frozen=True)
class RetryOutcome:
    decision: MemoryIntakeDecision | None
    attempts: int
    rejected_reasons: tuple[str, ...]
    root_causes: tuple[str, ...]
    final_failure: str | None

    @property
    def succeeded(self) -> bool:
        return self.decision is not None

    def payload(self) -> dict[str, Any]:
        return {
            "succeeded": self.succeeded,
            "attempts": self.attempts,
            "rejected_reasons": list(self.rejected_reasons),
            "root_causes": list(self.root_causes),
            "final_failure": self.final_failure,
        }


def retry_intake_decision(
    provider: IntakeProvider,
    *,
    conversation_text: str,
    related_memories: Sequence[Mapping[str, Any]],
    first_rejection: str,
    max_retries: int = 1,
) -> RetryOutcome:
    """Re-ask the model with the rejection reason as feedback, once by default.

    ``first_rejection`` is the reason CSD gave for rejecting the first attempt.
    ``related_memories`` should include the evidence/target context the model
    got wrong. The provider's ``decide`` is expected to accept an optional
    ``feedback`` argument; providers that do not support it are still called
    with the original arguments (the rejection is preserved in the outcome).
    """
    if not isinstance(first_rejection, str) or not first_rejection.strip():
        raise MemoryIntakeError("first_rejection must be non-empty")
    if not isinstance(max_retries, int) or isinstance(max_retries, bool) or max_retries < 0:
        raise MemoryIntakeError("max_retries must be a non-negative integer")

    reasons: list[str] = [first_rejection]
    causes: list[str] = [classify_rejection(first_rejection)]
    feedback = (
        "Your previous decision was REJECTED by CSD for this reason: "
        + first_rejection
        + ". Re-examine the evidence: quoted text must match the source span "
        "exactly, and any revision target must be a real accepted claim."
    )

    for _ in range(max_retries):
        try:
            # Providers may or may not accept feedback; try the richer call,
            # then fall back to the basic contract.
            try:
                decision = provider.decide(  # type: ignore[call-arg]
                    conversation_text, related_memories, feedback=feedback
                )
            except TypeError:
                decision = provider.decide(conversation_text, related_memories)
        except (MemoryIntakeError, RuntimeError, ValueError) as exc:
            causes.append(classify_rejection(str(exc)))
            continue
        return RetryOutcome(
            decision=decision,
            attempts=len(reasons) + 1,
            rejected_reasons=tuple(reasons),
            root_causes=tuple(causes),
            final_failure=None,
        )

    total_attempts = 1 + max_retries
    summary_causes = tuple(dict.fromkeys(causes))
    return RetryOutcome(
        decision=None,
        attempts=total_attempts,
        rejected_reasons=tuple(reasons),
        root_causes=summary_causes,
        final_failure=(
            f"intake rejected after {total_attempts} attempts; "
            f"root causes: {', '.join(summary_causes)}"
        ),
    )
