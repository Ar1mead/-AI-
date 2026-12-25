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
import logging
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence
import uuid

from core.csd import (
    CognitiveEvent,
    CognitiveMemoryStore,
    LayeredMemory,
    MemoryIntakeError,
    OllamaIntakeProvider,
    PriorMemoryContextError,
    build_prior_memory_context,
    related_memory_candidates,
    retry_intake_decision,
    resolve_accepted_claim_reference,
    verify_binding,
)
from core.csd.cognitive import (
    GROUNDED_PROPOSAL_EVENT,
    OBSERVATION_EVENT,
    CognitiveIntegrityError,
)
from .review_queue import ReviewQueue


class IntakeFlowError(RuntimeError):
    """The conversation-intake flow could not complete."""


class CognitiveStateCorruptedError(IntakeFlowError):
    """CSD reports an inconsistent projection or event history.

    This is NOT a normal intake failure. Retrieval errors and unbindable
    revision targets are recoverable and degrade (advisory context, a new
    memory). An integrity error means the authoritative store itself is
    inconsistent, so the intake flow must stop without writing anything that
    depends on it: no new memory, no revision link, no silent empty-candidate
    fallback. Host-level operators must repair/audit CSD before intake resumes.
    """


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


_log = logging.getLogger("qqbot_host.conversation_intake")


class RevisionTargetError(ValueError):
    """A model-proposed revision target cannot be bound to an accepted claim.

    Carries a stable ``reason`` code (never the conversation text) so callers
    can route the outcome without re-parsing exception strings.
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def resolve_revision_target(
    store: CognitiveMemoryStore,
    decision: Any,
    *,
    state_version: int,
) -> dict[str, str]:
    """Bind a model's ``revise`` advice to a real accepted claim.

    This is the single resolver used by BOTH the first attempt and the retry
    path, so the two can never drift apart again. It relies on CSD's own
    authority check (``resolve_accepted_claim_reference``) to verify that the
    target memory is accepted and that the claim genuinely belongs to it at the
    given state version; the returned digest is what CSD re-validates at
    decision time. Nothing here bypasses CSD.

    Raises ``RevisionTargetError`` (fail closed) when the advice cannot be
    bound. The caller decides how to degrade; this function never silently
    turns a revision into something else.

    ``CognitiveIntegrityError`` is NOT converted into ``RevisionTargetError``.
    A bad *target* is model advice we can replace with a new memory; an
    inconsistent CSD store is not. Letting it be caught by the "unbindable
    target" branch would disguise corruption as "the model picked a bad ID" and
    then write a fresh memory on top of a broken projection.
    """
    target_memory_id = getattr(decision, "target_memory_id", None)
    target_claim_id = getattr(decision, "target_claim_id", None)
    if not target_memory_id or not target_claim_id:
        raise RevisionTargetError("missing_target", "revise without target ids")
    try:
        resolved = resolve_accepted_claim_reference(
            store,
            memory_id=str(target_memory_id),
            claim_id=str(target_claim_id),
            expected_state_version=state_version,
        )
    except CognitiveIntegrityError:
        # Fail closed: store-level inconsistency, not a bad revision target.
        raise
    except (KeyError, ValueError, RuntimeError) as exc:
        # KeyError: unknown memory/claim. ValueError/RuntimeError: not accepted,
        # wrong state version, ambiguous lineage, or otherwise not bindable.
        raise RevisionTargetError(
            "unresolvable_target", f"{type(exc).__name__}: {exc}"[:300]
        ) from exc
    claim_digest = resolved.get("claim_digest") if isinstance(resolved, Mapping) else None
    if not isinstance(claim_digest, str) or not claim_digest:
        raise RevisionTargetError("missing_digest", "resolver returned no claim digest")
    return {
        "memory_id": str(target_memory_id),
        "claim_id": str(target_claim_id),
        "claim_digest": claim_digest,
    }


def _read_consistent_state_version(store: CognitiveMemoryStore) -> int:
    """Return the authoritative state version, but only after a consistency
    probe that covers BOTH event history and projections.

    ``get_state_snapshot()`` raises for an inconsistent event history, but it
    *swallows* a projection failure and only reports
    ``projection_consistent=False``. Reading only ``["state_version"]`` would
    therefore sail past a corrupted accepted-memory projection and append an
    observation before the retrieval step detects it. This helper turns that
    flag into the same ``CognitiveIntegrityError`` so every caller fails closed
    at the same point, before any write.

    Used by the pre-flight check and by the retry path (which re-reads the
    state version after the first proposal was rejected).
    """
    snapshot = store.get_state_snapshot()
    if not snapshot.get("projection_consistent", False):
        raise CognitiveIntegrityError(
            "CSD projections are inconsistent; run Recovery before intake"
        )
    return snapshot["state_version"]


def _load_related_candidates(
    store: CognitiveMemoryStore,
    conversation_text: str,
    *,
    state_version: int,
) -> list[dict[str, str]]:
    """Retrieve related accepted memories as revision candidates.

    Retrieval is advisory context for the model, so an ordinary failure here
    must not block intake -- but it must also not vanish. Two classes degrade:

    - ``PriorMemoryContextError``: expected, data-shaped (e.g. a malformed
      accepted-memory record). Logged as WARNING, candidates become empty.
    - any other unexpected exception: a program bug. Logged as ERROR with a
      traceback, candidates become empty.

    ``CognitiveIntegrityError`` is deliberately NOT degraded. It means CSD's
    authoritative projections/history are inconsistent; returning an empty
    candidate list would let the flow continue and write a new memory on top of
    a store that has already failed its own consistency check. It propagates so
    ``process_conversation_end`` can fail closed.
    """
    try:
        context = build_prior_memory_context(
            store.get_memories(),
            conversation_text,
            state_version=state_version,
        )
        return related_memory_candidates(context["memories"])
    except CognitiveIntegrityError:
        # Fail closed: never treat corruption as "no candidates".
        raise
    except PriorMemoryContextError as exc:
        _log.warning(
            "related-memory retrieval failed (expected data error): %s: %s",
            type(exc).__name__, exc,
        )
        return []
    except Exception as exc:  # noqa: BLE001 -- degrade, but record it
        _log.error(
            "related-memory retrieval failed (unexpected error): %s: %s",
            type(exc).__name__, exc,
            exc_info=True,
        )
        return []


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

    Fail-closed contract: if CSD raises ``CognitiveIntegrityError`` at any
    point, the flow returns ``status="failed"`` and writes no memory, no
    revision link and no sidecar entry. It never converts corrupted
    authoritative state into "no candidates", a new memory, or a revision.
    The verbatim observation already submitted before the failure is immutable
    source data and is intentionally left in place.
    """
    try:
        return _run_conversation_intake(
            store,
            conversation_text=conversation_text,
            source_ref=source_ref,
            provider=provider,
            review_queue=review_queue,
            sidecar_path=sidecar_path,
            max_retries=max_retries,
            observed_at=observed_at,
        )
    except CognitiveIntegrityError as exc:
        _log.error(
            "conversation intake aborted: CSD cognitive state is inconsistent "
            "(%s). No memory or revision was written.",
            type(exc).__name__,
        )
        return ConversationIntakeResult(
            "failed", None, None, None, 0,
            "cognitive_state_corrupted: CSD projections or event history are "
            "inconsistent; intake aborted without writing cognitive state",
        )


def _run_conversation_intake(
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
    """Body of the intake flow. May raise ``CognitiveIntegrityError``; the
    public ``process_conversation_end`` wrapper turns that into ``failed``."""
    if not isinstance(conversation_text, str) or not conversation_text.strip():
        raise IntakeFlowError("conversation_text must be non-empty")
    if not isinstance(source_ref, str) or not source_ref.strip():
        raise IntakeFlowError("source_ref must be non-empty")

    # 0. Integrity pre-flight, BEFORE any write.
    #
    # get_state_snapshot() derives the authoritative state version through the
    # decision-replay validator, so an inconsistent event history raises
    # CognitiveIntegrityError here -- while nothing has been written yet. This
    # is what makes the fail-closed guarantee reach the observation event:
    # without it, we would append an observation to a store we are about to
    # reject. The snapshot is reused below so the flow still takes one read.
    state_version = _read_consistent_state_version(store)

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

    # 2. Retrieve related accepted memories so the model can actually see
    #    prior claims it might be correcting. Without this the model was asked
    #    to pick a revision target from an empty list and could only hallucinate
    #    one. Selection is deterministic, bounded, and read-only; CSD still
    #    re-validates any chosen target at decision time.
    related = _load_related_candidates(
        store, conversation_text, state_version=state_version,
    )

    # 3. Model produces advice only.
    try:
        decision = provider.decide(conversation_text, related)
    except MemoryIntakeError as exc:
        review_queue.add(
            item_id=_uid("review"),
            failure_class="model_format",
            content=conversation_text,
            root_cause="format_error",
            detail=str(exc),
        )
        return ConversationIntakeResult("review_queued", None, None, None, 1, str(exc))

    revises = None
    if decision.action == "revise":
        try:
            revises = resolve_revision_target(store, decision, state_version=state_version)
        except RevisionTargetError as exc:
            # Owner decision (unchanged): a bad revision target -> store as new
            # memory. The degrade is recorded, not silent.
            _log.info(
                "revision target rejected on first attempt (%s); storing as new memory",
                exc.reason,
            )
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
            related_memories=related,
            first_rejection=rejection_reason,
            max_retries=max_retries,
        )
        attempts = retry.attempts
        if retry.succeeded and retry.decision is not None:
            decision = retry.decision
            # Same resolver as the first attempt: a retried "revise" must be
            # bound to a real accepted claim, never silently discarded.
            retry_state_version = _read_consistent_state_version(store)
            revises = None
            if decision.action == "revise":
                try:
                    revises = resolve_revision_target(
                        store, decision, state_version=retry_state_version,
                    )
                except RevisionTargetError as exc:
                    _log.info(
                        "revision target rejected on retry (%s); storing as new memory",
                        exc.reason,
                    )
                    revises = None
            proposal_id = _uid("prop-intake-retry")
            store.submit_event(_proposal_event(
                proposal_id=proposal_id,
                claims=[_source_claim(conversation_text, observation_event_id, _uid("claim-intake"))],
                state_version=retry_state_version,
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
    if not memory_id and isinstance(outcome, Mapping):
        # A fresh accept returns {"status","decision_event_id","sequence","reason"}
        # -- no "decision" key -- so read the immutable decision event by id.
        # get_event validates the envelope/payload digests but does NOT assert
        # projections, unlike get_memories(). That matters: the memory has
        # already been accepted above, so falling back to get_memories() after
        # acceptance could raise a projection integrity error and make the flow
        # report "failed, nothing written" while the memory is in fact written.
        accepted_decision_id = outcome.get("decision_event_id")
        if isinstance(accepted_decision_id, str) and accepted_decision_id:
            accepted_decision = store.get_event(accepted_decision_id)
            memory_id = accepted_decision["payload"].get("memory_id")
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
