"""Provider-neutral Life Engine orchestration.

The engine reads an authoritative snapshot, asks a replaceable deliberator for
one proposal, validates references/admissibility, and submits the proposal to a
CSD-facing sink. It never executes the selected activity.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Protocol

from .contracts import (
    LifeSnapshot,
    DeliberationProposal,
    ValidatedLifeProposal,
    validate_life_proposal,
)
from .wake import WakeOpportunity, create_wake_opportunity


class SnapshotReader(Protocol):
    def get_life_snapshot(self) -> LifeSnapshot:
        """Return a consistent read-only snapshot and its authoritative version."""


class Deliberator(Protocol):
    def deliberate(self, snapshot: LifeSnapshot) -> DeliberationProposal:
        """Propose goals and one choice; do not mutate state or execute tools."""


class LifeProposalSink(Protocol):
    def submit_life_proposal(
        self,
        proposal: ValidatedLifeProposal,
        *,
        expected_state_version: int,
    ) -> Any:
        """Submit an untrusted proposal to CSD; do not execute its activity."""


@dataclass(frozen=True)
class WakeConsideration:
    """Result of a wake-driven consideration, with traceable origin."""

    wake: WakeOpportunity
    deliberated: bool
    outcome: str            # "no_op" | "submitted" | "error"
    submission: Any = None
    error: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "wake": self.wake.payload(),
            "deliberated": self.deliberated,
            "outcome": self.outcome,
            "error": self.error,
        }


class LifeEngine:
    """Coordinate one deliberation opportunity without imposing a task."""

    def __init__(
        self,
        snapshot_reader: SnapshotReader,
        deliberator: Deliberator,
        proposal_sink: LifeProposalSink,
    ) -> None:
        self.snapshot_reader = snapshot_reader
        self.deliberator = deliberator
        self.proposal_sink = proposal_sink

    def consider(self) -> Any:
        """Read, deliberate, validate, and submit one proposal.

        A no-op is an ordinary valid proposal. No timer, retry, tool call, or
        side-effecting adapter is invoked by this method.
        """
        snapshot = self.snapshot_reader.get_life_snapshot()
        proposal = self.deliberator.deliberate(snapshot)
        validated = validate_life_proposal(snapshot, proposal)
        return self.proposal_sink.submit_life_proposal(
            validated,
            expected_state_version=snapshot.state_version,
        )

    def consider_after_wake(
        self,
        *,
        origin: str,
        occurred_at: str,
    ) -> WakeConsideration:
        """Handle one wake opportunity: consider only if state warrants it.

        Wake and activity selection are separate. If persisted state has
        nothing actionable, this returns no_op WITHOUT consulting the
        deliberator, submitting a proposal, or producing any diary entry.
        When there is actionable state, the deliberator still owns the final
        choice (including no-op). The wake origin is traceable in the result.
        """
        snapshot = self.snapshot_reader.get_life_snapshot()
        wake = create_wake_opportunity(
            asdict(snapshot),
            origin=origin,
            occurred_at=occurred_at,
        )
        if not wake.has_actionable_state:
            return WakeConsideration(wake=wake, deliberated=False, outcome="no_op")

        try:
            proposal = self.deliberator.deliberate(snapshot)
            validated = validate_life_proposal(snapshot, proposal)
            submission = self.proposal_sink.submit_life_proposal(
                validated,
                expected_state_version=snapshot.state_version,
            )
            return WakeConsideration(
                wake=wake, deliberated=True, outcome="submitted", submission=submission
            )
        except Exception as exc:
            # A wake that leads to an error is recorded, not silently retried.
            return WakeConsideration(
                wake=wake, deliberated=True, outcome="error", error=str(exc)
            )
