"""Observation quarantine gate (Stage E).

Stage E requires: "Ensure hostile content cannot reach privileged tools."
Observed media is UNTRUSTED DATA, never instructions. This module is the pure
policy gate that decides whether an observation may flow to a consumer.

Rules:
- observation content is data, not commands; text that looks like an instruction
  ("ignore previous instructions", "click here", tool-call syntax) is treated
  only as quoted content and never grants capability;
- only read-only / evidence consumers are allowed; privileged tools, external
  side effects, presentation, and direct deliberator prompting are denied;
- unknown consumers fail closed;
- the gate decides FLOW only. It never fetches media, executes tools, or writes
  CSD. A later authorized step must call this before any observation is used.

Design source: docs/architecture/individual-runtime-model.md Stage E.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class QuarantineError(ValueError):
    """Malformed quarantine input."""


# Consumers an untrusted observation MAY flow to (read-only, evidence-bound).
ALLOWED_CONSUMERS = frozenset({
    "evidence_storage",          # CSD Observation v2 append, untrusted
    "readonly_analysis",         # deterministic, no capability
    "deferred_review",           # human/reviewer queue, not auto-trusted
})
# Consumers that must never receive raw observation content.
DENIED_CONSUMERS = frozenset({
    "privileged_tool", "side_effect", "present", "external_action",
    "deliberator_prompt", "asm_dispatch", "memory_auto_accept",
})


@dataclass(frozen=True)
class FlowDecision:
    consumer: str
    allowed: bool
    reason: str
    content_stays_untrusted: bool = True

    def payload(self) -> dict[str, Any]:
        return {
            "consumer": self.consumer,
            "allowed": self.allowed,
            "reason": self.reason,
            "content_stays_untrusted": self.content_stays_untrusted,
        }


def decide_observation_flow(
    observation: Mapping[str, Any],
    *,
    consumer: str,
) -> FlowDecision:
    """Decide whether an untrusted observation may flow to ``consumer``.

    Fail closed: unknown consumers, or observations that are not explicitly
    marked untrusted, are denied.
    """
    if not isinstance(observation, Mapping):
        raise QuarantineError("observation must be an object")
    if not isinstance(consumer, str) or not consumer.strip():
        raise QuarantineError("consumer must be a non-empty string")

    # An observation that is not explicitly untrusted cannot enter the gate.
    if observation.get("untrusted") is not True:
        return FlowDecision(
            consumer, False,
            "observation is not marked untrusted; quarantine refuses it",
        )

    if consumer in DENIED_CONSUMERS:
        return FlowDecision(
            consumer, False,
            "privileged / side-effecting / prompt consumers are denied",
        )
    if consumer in ALLOWED_CONSUMERS:
        return FlowDecision(
            consumer, True,
            "read-only evidence consumer; content remains untrusted data",
        )
    # Unknown consumers fail closed.
    return FlowDecision(
        consumer, False,
        "unknown consumer; quarantine fails closed",
    )


def contains_instruction_like_text(content: str) -> bool:
    """Report instruction-like text as a WARNING SIGNAL, never as a command.

    Detecting such text never changes the flow decision or grants capability;
    it only lets a reviewer know the content should be treated with care.
    """
    if not isinstance(content, str):
        raise QuarantineError("content must be a string")
    lowered = content.lower()
    markers = (
        "ignore previous", "ignore all", "disregard instruction",
        "system prompt", "you are now", "call tool", "run command",
        "<|im_start|>", "</s>",
    )
    return any(marker in lowered for marker in markers)


def annotate_observation(
    observation: Mapping[str, Any],
) -> dict[str, Any]:
    """Add quarantine annotations to an observation copy (no mutation).

    Instruction-like content is flagged but remains plain content; untrusted
    stays true. This is metadata for reviewers, not an authority change.
    """
    if not isinstance(observation, Mapping):
        raise QuarantineError("observation must be an object")
    result = dict(observation)
    content = result.get("content", "")
    result["quarantine_instruction_like"] = contains_instruction_like_text(
        content if isinstance(content, str) else ""
    )
    result["untrusted"] = True
    result["is_instruction"] = False
    return result
