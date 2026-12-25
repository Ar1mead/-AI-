"""Tests for ADR 0003 claim-level memory revision proposals."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd import (
    CognitiveEvent,
    CognitiveMemoryStore,
    GroundedMemoryCandidate,
    GroundedMemoryProposalPipeline,
    GroundedSourceAssertion,
)
from core.csd.cognitive import OBSERVATION_EVENT
from core.csd.memory_revision import (
    MemoryRevisionError,
    build_memory_revision,
    verify_revision_proposal,
)


class MemoryRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "revision.sqlite3")
        self.quote = "The user prefers a window seat."
        self.store.submit_event(CognitiveEvent(
            event_id="evt-revision-source",
            occurred_at="2026-11-20T08:00:00+00:00",
            correlation_id="corr-revision-source",
            event_type=OBSERVATION_EVENT,
            source="test.revision",
            payload={
                "observation_id": "obs-revision-source",
                "observation_kind": "text_fixture",
                "content": self.quote,
                "source_ref": "fixture://revision-source",
                "observed_at": "2026-11-20T07:59:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))

        class Provider:
            provider_id = "test.revision_provider"
            provider_version = "1"

            def propose_grounded(inner_self, observation, *, state_version):
                return [GroundedMemoryCandidate(
                    proposal_id="revision-memory-proposal",
                    memory_kind="episodic_candidate",
                    source_assertions=[GroundedSourceAssertion(
                        claim_id="claim-window-seat",
                        text=self.quote,
                        quoted_text=self.quote,
                        start=0,
                        end=len(self.quote),
                    )],
                )]

        GroundedMemoryProposalPipeline(self.store, Provider()).propose_from_observation(
            "evt-revision-source"
        )
        self.store.evaluate_proposal("revision-memory-proposal")
        self.memory = self.store.get_memories()[0]
        self.memory_id = self.memory["memory_id"]
        self.version = self.store.get_state_snapshot()["state_version"]

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _build(self, **overrides):
        args = dict(
            proposal_id="revision-proposal-1",
            memory_id=self.memory_id,
            claim_id="claim-window-seat",
            new_claim_id="claim-quiet-corner",
            new_text="The user prefers a quiet corner seat.",
            epistemic_type="source_assertion",
            evidence_event_ids=["evt-revision-source"],
            reason="Later observation showed the earlier statement was inaccurate.",
        )
        args.update(overrides)
        return build_memory_revision(self.store, **args)

    def test_builds_revision_linked_to_exact_claim(self):
        p = self._build()
        self.assertEqual(p.revises_memory_id, self.memory_id)
        self.assertEqual(p.revises_claim_id, "claim-window-seat")
        self.assertTrue(p.revised_claim_digest.startswith("sha256:"))
        self.assertEqual(p.based_on_state_version, self.version)
        self.assertEqual(p.new_claim.claim_id, "claim-quiet-corner")
        self.assertEqual(p.new_claim.evidence_event_ids, ("evt-revision-source",))
        payload = p.payload()
        self.assertEqual(payload["proposal_kind"], "memory_revision.v1")
        self.assertEqual(payload["revises"]["claim_id"], "claim-window-seat")
        self.assertEqual(payload["new_claim"]["text"], "The user prefers a quiet corner seat.")

    def test_payload_verification_passes_for_exact_payload(self):
        p = self._build()
        verify_revision_proposal(p, payload=p.payload())

    def test_payload_verification_rejects_tampered_revision_link(self):
        p = self._build()
        payload = p.payload()
        payload["revises"]["claim_id"] = "some-other-claim"
        with self.assertRaises(MemoryRevisionError):
            verify_revision_proposal(p, payload=payload)

    def test_payload_verification_rejects_injected_authority_field(self):
        p = self._build()
        payload = p.payload()
        payload["new_claim"]["accepted"] = True
        with self.assertRaises(MemoryRevisionError):
            verify_revision_proposal(p, payload=payload)

    def test_unknown_target_claim_is_rejected(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(claim_id="claim-that-does-not-exist")

    def test_unknown_target_memory_is_rejected(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(memory_id="memory-that-does-not-exist")

    def test_revision_claim_id_must_differ_from_target(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(new_claim_id="claim-window-seat")

    def test_empty_evidence_is_rejected(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(evidence_event_ids=[])

    def test_unsupported_epistemic_type_is_rejected(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(epistemic_type="fact")

    def test_overlong_text_is_rejected(self):
        with self.assertRaises(MemoryRevisionError):
            self._build(new_text="x" * 5000)

    def test_building_a_revision_does_not_change_stored_memories(self):
        before = self.store.get_memories()
        self._build()
        after = self.store.get_memories()
        self.assertEqual(before, after)
        self.assertEqual(self.store.get_state_snapshot()["state_version"], self.version)


if __name__ == "__main__":
    unittest.main()


class RevisionChainViewTests(unittest.TestCase):
    """ADR 0004: current view by default, full chain on demand."""

    def _memory(self, memory_id, claim_id, text, revises=None):
        record = {
            "memory_id": memory_id,
            "claims": [{"claim_id": claim_id, "text": text, "epistemic_type": "source_assertion"}],
        }
        if revises is not None:
            record["revises"] = {"memory_id": revises[0], "claim_id": revises[1]}
        return record

    def setUp(self):
        self.memories = [
            self._memory("mem-1", "claim-1", "User likes window seats."),
            self._memory("mem-2", "claim-2", "User likes quiet corners.", revises=("mem-1", "claim-1")),
            self._memory("mem-3", "claim-3", "User likes quiet corners near the back.", revises=("mem-2", "claim-2")),
        ]

    def test_full_chain_preserves_chronological_order(self):
        from core.csd.memory_revision import revision_chain
        chain = revision_chain(self.memories, topic_claim_id="claim-1")
        self.assertEqual([m["memory_id"] for m in chain], ["mem-1", "mem-2", "mem-3"])
        self.assertEqual([m["_revision_claim_id"] for m in chain], ["claim-1", "claim-2", "claim-3"])

    def test_current_view_returns_latest_statement(self):
        from core.csd.memory_revision import current_claim_view
        current = current_claim_view(self.memories, topic_claim_id="claim-1")
        self.assertEqual(current["claim_id"], "claim-3")
        self.assertEqual(current["text"], "User likes quiet corners near the back.")

    def test_current_view_of_mid_chain_starts_there(self):
        from core.csd.memory_revision import current_claim_view
        current = current_claim_view(self.memories, topic_claim_id="claim-2")
        self.assertEqual(current["claim_id"], "claim-3")

    def test_unknown_lineage_returns_empty_or_none(self):
        from core.csd.memory_revision import current_claim_view, revision_chain
        self.assertEqual(revision_chain(self.memories, topic_claim_id="unknown"), [])
        self.assertIsNone(current_claim_view(self.memories, topic_claim_id="unknown"))

    def test_revision_chain_does_not_mutate_input(self):
        from core.csd.memory_revision import revision_chain
        before = [dict(m) for m in self.memories]
        revision_chain(self.memories, topic_claim_id="claim-1")
        self.assertEqual(self.memories, before)

    def test_chain_order_is_deterministic(self):
        from core.csd.memory_revision import revision_chain
        a = revision_chain(self.memories, topic_claim_id="claim-1")
        b = revision_chain(list(reversed(self.memories)), topic_claim_id="claim-1")
        self.assertEqual(
            [m["memory_id"] for m in a],
            [m["memory_id"] for m in b],
        )

    def test_successor_must_match_both_memory_and_claim(self):
        """A revises link whose claim_id matches but memory_id does not is a
        different lineage, not a successor. Matching on claim_id alone would
        cross memory boundaries."""
        from core.csd.memory_revision import current_claim_view, revision_chain
        memories = [
            self._memory("mem-1", "claim-1", "User likes window seats."),
            # A different memory that happens to reuse claim_id "claim-1" but
            # revises (mem-OTHER, claim-1) -- not mem-1's lineage.
            self._memory("mem-x", "claim-9", "Unrelated.", revises=("mem-other", "claim-1")),
        ]
        chain = revision_chain(memories, topic_claim_id="claim-1")
        self.assertEqual([m["memory_id"] for m in chain], ["mem-1"])
        self.assertEqual(current_claim_view(memories, topic_claim_id="claim-1")["claim_id"], "claim-1")


class RevisionChainEdgeCaseTests(unittest.TestCase):
    """ADR 0004: ambiguous/cyclic chains must fail closed, not silently pick."""

    def _memory(self, memory_id, claim_id, revises=None):
        record = {
            "memory_id": memory_id,
            "claims": [{"claim_id": claim_id, "text": "text"}],
        }
        if revises is not None:
            record["revises"] = {"memory_id": revises[0], "claim_id": revises[1]}
        return record

    def test_forked_chain_is_rejected(self):
        from core.csd.memory_revision import revision_chain, current_claim_view
        memories = [
            self._memory("m1", "c1"),
            self._memory("m2", "c2", revises=("m1", "c1")),
            self._memory("m3", "c3", revises=("m1", "c1")),
        ]
        with self.assertRaises(MemoryRevisionError):
            revision_chain(memories, topic_claim_id="c1")
        with self.assertRaises(MemoryRevisionError):
            current_claim_view(memories, topic_claim_id="c1")

    def test_cyclic_chain_is_rejected(self):
        from core.csd.memory_revision import revision_chain
        memories = [
            self._memory("m1", "c1", revises=("m2", "c2")),
            self._memory("m2", "c2", revises=("m1", "c1")),
        ]
        with self.assertRaises(MemoryRevisionError):
            revision_chain(memories, topic_claim_id="c1")
