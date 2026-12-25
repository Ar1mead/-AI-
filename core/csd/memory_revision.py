"""Claim-level correction proposals for accepted memories.

This module implements the boundary defined by ADR 0003:

- a correction is an *appended* new memory that explicitly revises an exact
  prior (memory_id, claim_id); the prior claim is never overwritten or voided;
- granularity is claim-level -- only the targeted claim is revised, other
  claims in the same memory are untouched;
- the builder is provider-neutral and never writes authoritative CSD state.

It validates the target against the accepted history through the existing
claim resolver, then produces an immutable, typed candidate that a later CSD
authority path may evaluate. Output here is always a proposal, never accepted
memory.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any, Mapping, Sequence

from .accepted_claim_references import (
    AcceptedClaimReferenceError,
    resolve_accepted_claim_reference,
)
from .cognitive import CognitiveMemoryStore


class MemoryRevisionError(ValueError):
    """A proposed correction is malformed or targets an unresolvable claim."""


MAX_TEXT = 4000
MAX_LIST_ITEMS = 16
MAX_REASON = 1000
EPISTEMIC_TYPES = {"source_assertion", "inference"}


def _canonical(value: Any) -> str:
    import json
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _digest(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _text(value: Any, field: str, *, maximum: int = MAX_TEXT) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoryRevisionError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise MemoryRevisionError(f"{field} exceeds {maximum} characters")
    return value


def _bounded_list(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > MAX_LIST_ITEMS:
        raise MemoryRevisionError(f"{field} must be a bounded list")
    items: list[str] = []
    for item in value:
        items.append(_text(item, f"{field} item", maximum=256))
    if len(set(items)) != len(items):
        raise MemoryRevisionError(f"{field} must not contain duplicates")
    return tuple(items)


@dataclass(frozen=True)
class RevisedClaim:
    claim_id: str
    text: str
    epistemic_type: str
    evidence_event_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class MemoryRevisionProposal:
    proposal_id: str
    revises_memory_id: str
    revises_claim_id: str
    revised_claim_digest: str
    new_claim: RevisedClaim
    based_on_state_version: int

    def payload(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "proposal_kind": "memory_revision.v1",
            "revises": {
                "memory_id": self.revises_memory_id,
                "claim_id": self.revises_claim_id,
                "claim_digest": self.revised_claim_digest,
            },
            "new_claim": {
                "claim_id": self.new_claim.claim_id,
                "text": self.new_claim.text,
                "epistemic_type": self.new_claim.epistemic_type,
                "evidence_event_ids": list(self.new_claim.evidence_event_ids),
                "reason": self.new_claim.reason,
            },
            "based_on_state_version": self.based_on_state_version,
        }


def build_memory_revision(
    store: CognitiveMemoryStore,
    *,
    proposal_id: str,
    memory_id: str,
    claim_id: str,
    new_claim_id: str,
    new_text: str,
    epistemic_type: str,
    evidence_event_ids: Sequence[str],
    reason: str,
) -> MemoryRevisionProposal:
    """Build a validated, non-persistent correction proposal.

    The target (memory_id, claim_id) must resolve to an accepted claim at the
    current authoritative state version. The produced proposal keeps an
    explicit, digest-bound `revises` link to that exact claim, so a later CSD
    authority path can reject it if history changes before acceptance.
    """
    proposal_id = _text(proposal_id, "proposal_id", maximum=256)
    memory_id = _text(memory_id, "memory_id", maximum=256)
    claim_id = _text(claim_id, "claim_id", maximum=256)
    new_claim_id = _text(new_claim_id, "new_claim_id", maximum=256)
    new_text = _text(new_text, "new_text")
    reason = _text(reason, "reason", maximum=MAX_REASON)
    if epistemic_type not in EPISTEMIC_TYPES:
        raise MemoryRevisionError("unsupported epistemic_type")
    evidence = _bounded_list(evidence_event_ids, "evidence_event_ids")
    if not evidence:
        raise MemoryRevisionError("new claim requires at least one evidence event")
    if new_claim_id == claim_id:
        raise MemoryRevisionError("revision claim_id must differ from the revised claim")

    state_version = store.get_state_snapshot()["state_version"]
    try:
        resolved = resolve_accepted_claim_reference(
            store,
            memory_id=memory_id,
            claim_id=claim_id,
            expected_state_version=state_version,
        )
    except (AcceptedClaimReferenceError, KeyError) as exc:
        raise MemoryRevisionError(
            "revision target must be an accepted claim in current CSD history"
        ) from exc
    target_claim = resolved["claim"]
    if not isinstance(target_claim, Mapping) or not str(target_claim.get("text", "")).strip():
        raise MemoryRevisionError("resolved target claim is malformed")

    revised_claim_digest = _digest(_canonical(target_claim))
    new_claim = RevisedClaim(
        claim_id=new_claim_id,
        text=new_text,
        epistemic_type=epistemic_type,
        evidence_event_ids=evidence,
        reason=reason,
    )
    return MemoryRevisionProposal(
        proposal_id=proposal_id,
        revises_memory_id=memory_id,
        revises_claim_id=claim_id,
        revised_claim_digest=revised_claim_digest,
        new_claim=new_claim,
        based_on_state_version=state_version,
    )


def verify_revision_proposal(
    proposal: MemoryRevisionProposal,
    *,
    payload: Mapping[str, Any],
) -> None:
    """Verify that a durable payload matches a built proposal exactly.

    Used by later validation paths to detect tampering with the revision link
    or the new claim without re-deriving semantics.
    """
    if not isinstance(payload, Mapping):
        raise MemoryRevisionError("revision payload must be an object")
    if dict(payload) != proposal.payload():
        raise MemoryRevisionError("revision payload does not match the built proposal")


# ---------------------------------------------------------------------------
# ADR 0004: current view vs full revision chain
# ---------------------------------------------------------------------------

def _revision_link(memory: Mapping[str, Any]) -> tuple[str, str] | None:
    """Return (revises_memory_id, revises_claim_id) if this memory is a revision."""
    link = memory.get("revises")
    if not isinstance(link, Mapping):
        return None
    memory_id = link.get("memory_id")
    claim_id = link.get("claim_id")
    if isinstance(memory_id, str) and isinstance(claim_id, str):
        return (memory_id, claim_id)
    return None


def current_claim_view(
    memories: Sequence[Mapping[str, Any]],
    *,
    topic_claim_id: str,
) -> dict[str, Any] | None:
    """Return the latest claim revision for a claim lineage.

    ``topic_claim_id`` identifies the lineage root (the original claim id).
    A memory whose ``revises`` link points at the root, or at any descendant
    reached through the chain, is considered part of this lineage. The most
    recently linked revision is returned; ties cannot occur because each
    revision must point at exactly one predecessor.

    This is the "current view" of ADR 0004. It never mutates or filters the
    supplied records; callers retain the full history for deep retrieval.
    """
    if not isinstance(topic_claim_id, str) or not topic_claim_id.strip():
        raise MemoryRevisionError("topic_claim_id must be a non-empty string")
    chain = revision_chain(memories, topic_claim_id=topic_claim_id)
    if not chain:
        return None
    latest = chain[-1]
    claims = latest.get("claims", [])
    if not isinstance(claims, list):
        return None
    for claim in claims:
        if isinstance(claim, Mapping) and claim.get("claim_id") == chain[-1].get("_revision_claim_id"):
            return dict(claim)
    return dict(claims[-1]) if claims and isinstance(claims[-1], Mapping) else None


def revision_chain(
    memories: Sequence[Mapping[str, Any]],
    *,
    topic_claim_id: str,
) -> list[dict[str, Any]]:
    """Return the full original -> ... -> latest chain for a claim lineage.

    Each returned record is a shallow copy of the supplied memory with an
    added ``_revision_claim_id`` hint (the claim that carries this revision).
    The input sequence is never modified. Unknown lineages return an empty
    list.
    """
    records = [dict(m) for m in memories if isinstance(m, Mapping)]
    by_claim: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        claims = record.get("claims", [])
        if not isinstance(claims, list):
            continue
        for claim in claims:
            if isinstance(claim, Mapping) and isinstance(claim.get("claim_id"), str):
                by_claim.setdefault(claim["claim_id"], []).append(record)

    root_records = by_claim.get(topic_claim_id, [])
    if not root_records:
        return []
    root = dict(root_records[0])
    root["_revision_claim_id"] = topic_claim_id
    chain = [root]
    current_claim_id = topic_claim_id

    # Follow revises links forward. A record is a successor when its revises
    # link points at (the current memory, the current claim) in the chain.
    # Both parts are required: claim_id alone is not globally unique across
    # memories, so matching on claim_id only could follow a revision that
    # belongs to a different memory lineage.
    # Per ADR 0004, an ambiguous branch (two revisions of the same claim) and
    # a cycle are NOT silently resolved -- that is a genuine conflict the user
    # must decide. Fail closed.
    visited_claims: set[str] = {topic_claim_id}
    visited_memories: set[str] = {str(root.get("memory_id", ""))}
    while True:
        successors: list[tuple[str, dict[str, Any], str]] = []
        current_memory_id = str(chain[-1].get("memory_id", ""))
        for record in records:
            link = _revision_link(record)
            if link is None or link[1] != current_claim_id:
                continue
            if link[0] != current_memory_id:
                continue
            claims = record.get("claims", [])
            for claim in claims:
                if isinstance(claim, Mapping) and isinstance(claim.get("claim_id"), str):
                    successors.append((str(record.get("memory_id", "")), record, claim["claim_id"]))
                    break
        if not successors:
            break
        if len(successors) > 1:
            raise MemoryRevisionError(
                "ambiguous revision chain: multiple claims revise the same target"
            )
        _, successor, claim_id = successors[0]
        if claim_id in visited_claims or str(successor.get("memory_id", "")) in visited_memories:
            raise MemoryRevisionError("cyclic revision chain")
        enriched = dict(successor)
        enriched["_revision_claim_id"] = claim_id
        chain.append(enriched)
        visited_claims.add(claim_id)
        visited_memories.add(str(successor.get("memory_id", "")))
        current_claim_id = claim_id
    return chain


def build_revision_proposal_event(
    *,
    event_id: str,
    proposal_id: str,
    occurred_at: str,
    claims: Sequence[Mapping[str, Any]],
    origin: Mapping[str, str],
    based_on_state_version: int,
    revises_memory_id: str,
    revises_claim_id: str,
    revises_claim_digest: str,
    correlation_id: str | None = None,
) -> Any:
    """Build a CSD-submittable grounded proposal event for a revision.

    The caller supplies fully-grounded claims (each with a real text evidence
    span into an observed event) and the digest of the exact accepted claim
    being revised. Evidence grounding is NOT relaxed: this is a normal grounded
    proposal carrying an extra, validated ``revises`` link (ADR 0003).

    Returns a CognitiveEvent from .cognitive (imported lazily to avoid a cycle).
    """
    from .cognitive import CognitiveEvent, GROUNDED_PROPOSAL_EVENT

    proposal_id = _text(proposal_id, "proposal_id", maximum=256)
    event_id = _text(event_id, "event_id", maximum=256)
    revises_memory_id = _text(revises_memory_id, "revises_memory_id", maximum=256)
    revises_claim_id = _text(revises_claim_id, "revises_claim_id", maximum=256)
    revises_claim_digest = _text(revises_claim_digest, "revises_claim_digest", maximum=128)
    if not str(revises_claim_digest).startswith("sha256:"):
        raise MemoryRevisionError("revises_claim_digest must be a sha256 digest")
    if (
        not isinstance(based_on_state_version, int)
        or isinstance(based_on_state_version, bool)
        or based_on_state_version < 0
    ):
        raise MemoryRevisionError("based_on_state_version must be a non-negative integer")
    if not isinstance(claims, (list, tuple)) or not claims:
        raise MemoryRevisionError("claims must be a non-empty list")
    if not isinstance(origin, Mapping) or set(origin) != {"component", "version"}:
        raise MemoryRevisionError("origin must contain only component and version")

    payload = {
        "proposal_id": proposal_id,
        "memory_kind": "episodic_candidate",
        "claims": [dict(c) for c in claims],
        "origin": {"component": str(origin["component"]), "version": str(origin["version"])},
        "based_on": {"state_version": based_on_state_version},
        "operation": "revise",
        "revises": {
            "memory_id": revises_memory_id,
            "claim_id": revises_claim_id,
            "claim_digest": revises_claim_digest,
        },
    }
    return CognitiveEvent(
        event_id=event_id,
        occurred_at=occurred_at,
        correlation_id=correlation_id or f"cross-episode-revision:{proposal_id}",
        event_type=GROUNDED_PROPOSAL_EVENT,
        source=f"revision.pipeline:{origin['component']}",
        payload=payload,
    )
