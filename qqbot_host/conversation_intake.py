"""Conversation-end orchestration: the one entry that wires all the pieces.

This is the "wire" the owner asked for. Every piece already exists as a tested
module; this function runs them in order for one conversation:

  1. persist the verbatim conversation as an observation (never lost);
  2. ask the model for an intake decision (summary / new|revise / importance);
  3. build a grounded proposal whose claim is the VERBATIM text (CSD requires
     exact source spans), keeping the model summary as a separate layer;
  4. CSD evaluates through its own authority path;
  5. on success, record the layered memory (summary + source binding);
  6. on failure, retry once with feedback, then enqueue for operator review.

Architecture boundary: this lives in the Host/orchestration layer. It does not
change CSD authority -- the model still only proposes, and CSD still decides.
It never overwrites history and never accepts memory on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence
import uuid

from core.csd import (
    CognitiveEvent,
    CognitiveMemoryStore,
    LayeredMemory,
    MemoryIntakeError,
    OllamaIntakeProvider,
    retry_intake_decision,
    resolve_accepted_claim_reference,
    verify_binding,
)
from core.csd.cognitive import (
    GROUNDED_PROPOSAL_EVENT,
    OBSERVATION_EVENT,
)
from .review_queue import ReviewQueue


class IntakeFlowError(RuntimeError):
    """The conversation-intake flow could not complete."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class ConversationIntakeResult:
    status: str            # stored | revision_stored | review_queued | failed
    memory_id: str | None
    summary: str | None
    action: str | None
    attempts: int
    reason: str

    def payload(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "memory_id": self.memory_id,
            "summary": self.summary,
            "action": self.action,
            "attempts": self.attempts,
            "reason": self.reason,
        }


class DecisionProvider(Protocol):
    def decide(self, conversation_text: str, related: Sequence[Mapping[str, Any]], **kw: Any) -> Any: ...


def _source_claim(text: str, event_id: str, claim_id: str) -> dict[str, Any]:
    """Build a verbatim source assertion spanning the whole observation.

    ``event_id`` must be the observation EVENT's id (not its observation_id),
    because CSD resolves evidence by event id.

    The model's summary is NOT used here: CSD requires claim.text to equal the
    exact quoted span. The summary lives in the layered sidecar instead.
    """
    start, end = 0, len(text)
    return {
        "claim_id": claim_id,
        "text": text,
        "epistemic_type": "source_assertion",
        "evidence": [{
            "event_id": event_id,
            "locator": {
                "kind": "text_range",
                "unit": "unicode_codepoint",
                "start": start,
                "end": end,
            },
            "quoted_text": text,
        }],
        "uncertainty": {"label": "directly_quoted", "confidence": None},
    }


def _proposal_event(
    *,
    proposal_id: str,
    claims: list[dict[str, Any]],
    state_version: int,
    revises: Mapping[str, Any] | None = None,
) -> CognitiveEvent:
    payload: dict[str, Any] = {
        "proposal_id": proposal_id,
        "memory_kind": "episodic_candidate",
        "claims": claims,
        "origin": {"component": "qqbot.conversation_intake", "version": "0.1"},
        "based_on": {"state_version": state_version},
        "operation": "revise" if revises else "create",
    }
    if revises:
        payload["revises"] = dict(revises)
    return CognitiveEvent(
        event_id=_uid("evt-intake-proposal"),
        occurred_at=_now(),
        correlation_id=f"intake:{proposal_id}",
        event_type=GROUNDED_PROPOSAL_EVENT,
        source="qqbot.conversation_intake",
        payload=payload,
    )


def process_conversation_end(
    store: CognitiveMemoryStore,
    *,
    conversation_text: str,
    source_ref: str,
    provider: DecisionProvider,
    review_queue: ReviewQueue,
    sidecar_path: Path | str | None = None,
    max_retries: int = 1,
    observed_at: str | None = None,
) -> ConversationIntakeResult:
    """Run the full intake flow for one finished conversation.

    ``provider`` is injectable so the flow is testable without a live model;
    production passes OllamaIntakeProvider. ``sidecar_path`` stores the model
    summary bound to the accepted memory_id (ADR 0011); when omitted, a
    sibling ``.qqbot-data/layered_memories.json`` is used next to the store.
    """
    if not isinstance(conversation_text, str) or not conversation_text.strip():
        raise IntakeFlowError("conversation_text must be non-empty")
    if not isinstance(source_ref, str) or not source_ref.strip():
        raise IntakeFlowError("source_ref must be non-empty")

    when = observed_at or _now()
    observation_id = _uid("obs-intake")

    # 1. Persist the verbatim observation first -- it is never lost, regardless
    # of what the model later decides.
    observation_event_id = _uid("evt-intake-observation")
    store.submit_event(CognitiveEvent(
        event_id=observation_event_id,
        occurred_at=when,
        correlation_id=f"intake:{observation_id}",
        event_type=OBSERVATION_EVENT,
        source="qqbot.conversation_intake",
        payload={
            "observation_id": observation_id,
            "observation_kind": "conversation_fixture",
            "content": conversation_text,
            "source_ref": source_ref,
            "observed_at": when,
            "coverage": {"modality": "text", "complete_for_fixture": True},
        },
    ))

    # 2. Model produces advice only.
    try:
        decision = provider.decide(conversation_text, [])
    except MemoryIntakeError as exc:
        review_queue.add(
            item_id=_uid("review"),
            failure_class="model_format",
            content=conversation_text,
            root_cause="format_error",
            detail=str(exc),
        )
        return ConversationIntakeResult("review_queued", None, None, None, 1, str(exc))

    state_version = store.get_state_snapshot()["state_version"]
    revises = None
    if decision.action == "revise":
        if not decision.target_memory_id or not decision.target_claim_id:
            # A revision without a target cannot be grounded; treat as new.
            revises = None
        else:
            try:
                resolved = resolve_accepted_claim_reference(
                    store,
                    memory_id=decision.target_memory_id,
                    claim_id=decision.target_claim_id,
                    expected_state_version=state_version,
                )
                revises = {
                    "memory_id": decision.target_memory_id,
                    "claim_id": decision.target_claim_id,
                    "claim_digest": resolved["claim_digest"],
                }
            except (KeyError, ValueError, RuntimeError):
                # Owner decision: a bad revision target -> store as new memory.
                revises = None

    claim = _source_claim(conversation_text, observation_event_id, _uid("claim-intake"))
    proposal_id = _uid("prop-intake")
    store.submit_event(_proposal_event(
        proposal_id=proposal_id,
        claims=[claim],
        state_version=state_version,
        revises=revises,
    ))

    outcome = store.evaluate_proposal(proposal_id)
    decision_event = outcome.get("decision") if isinstance(outcome, Mapping) else None
    result = decision_event.get("outcome") if isinstance(decision_event, Mapping) else outcome.get("status")

    attempts = 1
    if result != "accepted":
        rejection_reason = ""
        if isinstance(decision_event, Mapping):
            rejection_reason = str(decision_event.get("reason", ""))
        else:
            rejection_reason = str(outcome.get("status", "rejected"))

        # One feedback-driven retry with the exact rejection reason.
        retry = retry_intake_decision(
            provider,
            conversation_text=conversation_text,
            related_memories=[],
            first_rejection=rejection_reason,
            max_retries=max_retries,
        )
        attempts = retry.attempts
        if retry.succeeded and retry.decision is not None:
            decision = retry.decision
            revises = None  # retried as a fresh, fully-grounded new memory
            proposal_id = _uid("prop-intake-retry")
            store.submit_event(_proposal_event(
                proposal_id=proposal_id,
                claims=[_source_claim(conversation_text, observation_event_id, _uid("claim-intake"))],
                state_version=store.get_state_snapshot()["state_version"],
                revises=revises,
            ))
            outcome = store.evaluate_proposal(proposal_id)
            decision_event = outcome.get("decision") if isinstance(outcome, Mapping) else None
            result = decision_event.get("outcome") if isinstance(decision_event, Mapping) else outcome.get("status")

        if result != "accepted":
            failure_class = "quote_mismatch" if "quote" in rejection_reason.lower() else "model_format"
            review_queue.add(
                item_id=_uid("review"),
                failure_class=failure_class,
                content=conversation_text,
                root_cause=failure_class,
                detail=f"{rejection_reason} | retry: {retry.final_failure or 'succeeded-but-rejected'}",
            )
            return ConversationIntakeResult(
                "review_queued", None, decision.summary, decision.action,
                attempts, rejection_reason,
            )

    # 3. Success: find the memory id from the decision and persist the summary
    # layer bound to the verbatim source (ADR 0011).
    memory_id = None
    if isinstance(decision_event, Mapping):
        memory_id = decision_event.get("memory_id")
    if not memory_id:
        memories = store.get_memories()
        memory_id = memories[-1]["memory_id"] if memories else None
    if not memory_id:
        raise IntakeFlowError("accepted decision produced no memory_id")

    layered = LayeredMemory(
        memory_id=str(memory_id),
        summary=decision.summary,
        source_text=conversation_text,
        source_event_ids=(observation_id,),
    )
    verify_binding(layered, source_event_texts=[conversation_text])
    sidecar = Path(sidecar_path) if sidecar_path else Path(".qqbot-data") / "layered_memories.json"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    records: dict[str, Any] = {}
    if sidecar.exists():
        try:
            loaded = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(loaded, Mapping):
                records = dict(loaded)
        except (OSError, ValueError):
            records = {}
    records[layered.memory_id] = layered.payload()
    sidecar.write_text(
        json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    status = "revision_stored" if revises else "stored"
    return ConversationIntakeResult(
        status, layered.memory_id, layered.summary, decision.action,
        attempts, "accepted by CSD",
    )
