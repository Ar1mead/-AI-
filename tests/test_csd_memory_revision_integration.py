"""End-to-end: a revision accepted through CSD authority survives Recovery.

This verifies the ADR 0003 wiring: a revises-marked grounded proposal goes
through the same Event Submit -> CSD decision -> accepted memory -> Recovery
path as any other memory, with the revision link preserved and validated.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd import (
    CognitiveEvent,
    CognitiveMemoryStore,
)
from core.csd.cognitive import (
    GROUNDED_PROPOSAL_EVENT,
    OBSERVATION_EVENT,
    CognitiveIntegrityError,
)
from core.csd.memory_revision import current_claim_view, revision_chain
from core.csd.accepted_claim_references import resolve_accepted_claim_reference


class RevisionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "revision_e2e.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _observation(self, event_id, text):
        self.store.submit_event(CognitiveEvent(
            event_id=event_id,
            occurred_at="2026-11-20T08:00:00+00:00",
            correlation_id=f"corr-{event_id}",
            event_type=OBSERVATION_EVENT,
            source="test.revision_e2e",
            payload={
                "observation_id": f"obs-{event_id}",
                "observation_kind": "text_fixture",
                "content": text,
                "source_ref": f"fixture://{event_id}",
                "observed_at": "2026-11-20T07:59:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))

    def _source_claim(self, claim_id, quote, event_id):
        text = self.store.get_event(event_id)["payload"]["content"]
        return {
            "claim_id": claim_id,
            "text": quote,
            "epistemic_type": "source_assertion",
            "evidence": [{
                "event_id": event_id,
                "locator": {
                    "kind": "text_range",
                    "unit": "unicode_codepoint",
                    "start": text.index(quote),
                    "end": text.index(quote) + len(quote),
                },
                "quoted_text": quote,
            }],
            "uncertainty": {"label": "directly_quoted", "confidence": None},
        }

    def _proposal(self, *, event_id, proposal_id, claims, state_version, revises=None):
        payload = {
            "proposal_id": proposal_id,
            "memory_kind": "episodic_candidate",
            "claims": claims,
            "origin": {"component": "test.revision_e2e", "version": "0.1"},
            "based_on": {"state_version": state_version},
            "operation": "revise" if revises else "create",
        }
        if revises:
            payload["revises"] = revises
        return CognitiveEvent(
            event_id=event_id,
            occurred_at="2026-11-20T09:00:00+00:00",
            correlation_id=f"corr-{proposal_id}",
            event_type=GROUNDED_PROPOSAL_EVENT,
            source="test.revision_e2e",
            payload=payload,
        )

    def test_revision_is_accepted_with_link_and_survives_recovery(self):
        first_text = "The user chose the window seat."
        second_text = "The user chose the quiet corner."
        self._observation("evt-obs-window", first_text)
        self._observation("evt-obs-corner", second_text)

        self.store.submit_event(self._proposal(
            event_id="evt-prop-original",
            proposal_id="prop-original",
            claims=[self._source_claim("claim-window", "window seat", "evt-obs-window")],
            state_version=0,
        ))
        self.store.evaluate_proposal("prop-original")
        original = self.store.get_memories()[0]
        self.assertNotIn("revises", original)

        version = self.store.get_state_snapshot()["state_version"]
        resolved = resolve_accepted_claim_reference(
            self.store,
            memory_id=original["memory_id"],
            claim_id="claim-window",
            expected_state_version=version,
        )
        claim_digest = resolved["claim_digest"]

        self.store.submit_event(self._proposal(
            event_id="evt-prop-revision",
            proposal_id="prop-revision",
            claims=[self._source_claim("claim-corner", "quiet corner", "evt-obs-corner")],
            state_version=version,
            revises={
                "memory_id": original["memory_id"],
                "claim_id": "claim-window",
                "claim_digest": claim_digest,
            },
        ))
        decision = self.store.evaluate_proposal("prop-revision")
        self.assertEqual(decision["status"], "accepted")

        memories = self.store.get_memories()
        self.assertEqual(len(memories), 2)
        revised = memories[1]
        self.assertEqual(revised["operation"], "revise")
        self.assertEqual(revised["revises"]["claim_id"], "claim-window")

        chain = revision_chain(memories, topic_claim_id="claim-window")
        self.assertEqual([m["memory_id"] for m in chain], [original["memory_id"], revised["memory_id"]])
        current = current_claim_view(memories, topic_claim_id="claim-window")
        self.assertEqual(current["claim_id"], "claim-corner")

        # Recovery rebuilds from the event log; the revision link must persist.
        self.store.close()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "revision_e2e.sqlite3")
        self.store.recover()
        after = self.store.get_memories()
        self.assertEqual(len(after), 2)
        self.assertEqual(after[1]["revises"]["claim_id"], "claim-window")
        self.assertEqual(
            [m["memory_id"] for m in revision_chain(after, topic_claim_id="claim-window")],
            [original["memory_id"], revised["memory_id"]],
        )

    def test_revision_with_stale_claim_digest_is_rejected(self):
        self._observation("evt-obs-a", "Preferred the window.")
        self._observation("evt-obs-b", "Now prefers the corner.")
        self.store.submit_event(self._proposal(
            event_id="evt-p-a", proposal_id="p-a",
            claims=[self._source_claim("claim-a", "window", "evt-obs-a")],
            state_version=0,
        ))
        self.store.evaluate_proposal("p-a")
        original = self.store.get_memories()[0]
        version = self.store.get_state_snapshot()["state_version"]

        self.store.submit_event(self._proposal(
            event_id="evt-p-bad", proposal_id="p-bad",
            claims=[self._source_claim("claim-b", "corner", "evt-obs-b")],
            state_version=version,
            revises={
                "memory_id": original["memory_id"],
                "claim_id": "claim-a",
                "claim_digest": "sha256:" + "0" * 64,
            },
        ))
        with self.assertRaises(Exception):
            self.store.evaluate_proposal("p-bad")
        self.assertEqual(len(self.store.get_memories()), 1)

    def test_second_revision_of_same_claim_is_rejected_as_fork(self):
        """ADR 0003/0004 fork guard.

        Before the guard, CSD accepted two revisions that both targeted the
        same (memory_id, claim_id). The accepted state was then unreadable:
        ``revision_chain``/``current_claim_view`` raised "ambiguous revision
        chain" while consistency checks and Recovery treated the log as valid.
        The store must reject the second revision at decision time.
        """
        self._observation("evt-obs-window", "The user chose the window seat.")
        self._observation("evt-obs-corner", "The user chose the quiet corner.")
        self._observation("evt-obs-aisle", "The user chose the aisle seat.")
        self.store.submit_event(self._proposal(
            event_id="evt-p-original", proposal_id="p-original",
            claims=[self._source_claim("claim-window", "window seat", "evt-obs-window")],
            state_version=0,
        ))
        self.store.evaluate_proposal("p-original")
        original = self.store.get_memories()[0]
        version = self.store.get_state_snapshot()["state_version"]
        resolved = resolve_accepted_claim_reference(
            self.store, memory_id=original["memory_id"], claim_id="claim-window",
            expected_state_version=version,
        )
        target = {
            "memory_id": original["memory_id"],
            "claim_id": "claim-window",
            "claim_digest": resolved["claim_digest"],
        }

        # First revision of claim-window: accepted.
        self.store.submit_event(self._proposal(
            event_id="evt-p-rev1", proposal_id="p-rev1",
            claims=[self._source_claim("claim-corner", "quiet corner", "evt-obs-corner")],
            state_version=version, revises=target,
        ))
        first = self.store.evaluate_proposal("p-rev1")
        self.assertEqual(first["status"], "accepted")

        # Second revision of the SAME claim: must be rejected as a fork.
        version_after_first = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(self._proposal(
            event_id="evt-p-rev2", proposal_id="p-rev2",
            claims=[self._source_claim("claim-aisle", "aisle seat", "evt-obs-aisle")],
            state_version=version_after_first, revises=target,
        ))
        with self.assertRaises(CognitiveIntegrityError) as ctx:
            self.store.evaluate_proposal("p-rev2")
        self.assertIn("revision fork rejected", str(ctx.exception))

        # The store must remain in the readable single-chain state.
        memories = self.store.get_memories()
        self.assertEqual(
            [m["proposal_id"] for m in memories], ["p-original", "p-rev1"],
        )
        chain = revision_chain(memories, topic_claim_id="claim-window")
        self.assertEqual(
            [m["memory_id"] for m in chain],
            [original["memory_id"], memories[1]["memory_id"]],
        )
        self.assertEqual(
            current_claim_view(memories, topic_claim_id="claim-window")["claim_id"],
            "claim-corner",
        )

        # Recovery from the event log must reproduce the same readable state.
        self.store.close()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "revision_e2e.sqlite3")
        self.store.recover()
        recovered = self.store.get_memories()
        self.assertEqual([m["proposal_id"] for m in recovered], ["p-original", "p-rev1"])
        self.assertEqual(
            current_claim_view(recovered, topic_claim_id="claim-window")["claim_id"],
            "claim-corner",
        )

    def test_chain_revision_of_a_different_claim_in_same_memory_is_allowed(self):
        """The fork guard is claim-scoped, not memory-scoped.

        Revising a *different* claim of the same original memory is a legitimate
        second revision and must still be accepted; only a second revision of the
        *same* claim is a fork.
        """
        self._observation("evt-obs-m1", "The user chose the window seat and paid cash.")
        self._observation("evt-obs-m2", "The user chose the quiet corner.")
        self._observation("evt-obs-m3", "The user paid by card.")
        self.store.submit_event(self._proposal(
            event_id="evt-p-m1", proposal_id="p-m1",
            claims=[
                self._source_claim("claim-seat", "window seat", "evt-obs-m1"),
                self._source_claim("claim-pay", "paid cash", "evt-obs-m1"),
            ],
            state_version=0,
        ))
        self.store.evaluate_proposal("p-m1")
        original = self.store.get_memories()[0]
        version = self.store.get_state_snapshot()["state_version"]
        seat = resolve_accepted_claim_reference(
            self.store, memory_id=original["memory_id"], claim_id="claim-seat",
            expected_state_version=version,
        )["claim_digest"]
        pay = resolve_accepted_claim_reference(
            self.store, memory_id=original["memory_id"], claim_id="claim-pay",
            expected_state_version=version,
        )["claim_digest"]

        self.store.submit_event(self._proposal(
            event_id="evt-p-m2", proposal_id="p-m2",
            claims=[self._source_claim("claim-corner", "quiet corner", "evt-obs-m2")],
            state_version=version,
            revises={"memory_id": original["memory_id"], "claim_id": "claim-seat", "claim_digest": seat},
        ))
        self.assertEqual(self.store.evaluate_proposal("p-m2")["status"], "accepted")
        version2 = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(self._proposal(
            event_id="evt-p-m3", proposal_id="p-m3",
            claims=[self._source_claim("claim-card", "paid by card", "evt-obs-m3")],
            state_version=version2,
            revises={"memory_id": original["memory_id"], "claim_id": "claim-pay", "claim_digest": pay},
        ))
        self.assertEqual(self.store.evaluate_proposal("p-m3")["status"], "accepted")
        self.assertEqual(len(self.store.get_memories()), 3)
        # Each lineage is a clean single chain.
        memories = self.store.get_memories()
        self.assertEqual(len(revision_chain(memories, topic_claim_id="claim-seat")), 2)
        self.assertEqual(len(revision_chain(memories, topic_claim_id="claim-pay")), 2)


if __name__ == "__main__":
    unittest.main()


class RevisionProposalBuilderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "revision_builder.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_builder_output_is_submittable_and_accepted(self):
        from core.csd.memory_revision import build_revision_proposal_event

        text = "The user chose the window seat."
        new_text = "The user chose the quiet corner."
        self.store.submit_event(CognitiveEvent(
            event_id="evt-b-obs1", occurred_at="2026-11-20T08:00:00+00:00",
            correlation_id="c1", event_type=OBSERVATION_EVENT, source="test",
            payload={
                "observation_id": "o1", "observation_kind": "text_fixture",
                "content": text, "source_ref": "fixture://1",
                "observed_at": "2026-11-20T07:59:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))
        self.store.submit_event(CognitiveEvent(
            event_id="evt-b-obs2", occurred_at="2026-11-20T08:01:00+00:00",
            correlation_id="c2", event_type=OBSERVATION_EVENT, source="test",
            payload={
                "observation_id": "o2", "observation_kind": "text_fixture",
                "content": new_text, "source_ref": "fixture://2",
                "observed_at": "2026-11-20T08:00:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))

        def claim(cid, quote, eid):
            t = self.store.get_event(eid)["payload"]["content"]
            s = t.index(quote)
            return {
                "claim_id": cid, "text": quote, "epistemic_type": "source_assertion",
                "evidence": [{
                    "event_id": eid,
                    "locator": {"kind": "text_range", "unit": "unicode_codepoint", "start": s, "end": s + len(quote)},
                    "quoted_text": quote,
                }],
                "uncertainty": {"label": "directly_quoted", "confidence": None},
            }

        # first accepted memory via normal proposal
        self.store.submit_event(self._proposal_for_builder(
            "evt-b-p1", "p1", [claim("c-old", "window seat", "evt-b-obs1")], 0
        ))
        self.store.evaluate_proposal("p1")
        original = self.store.get_memories()[0]
        version = self.store.get_state_snapshot()["state_version"]
        resolved = resolve_accepted_claim_reference(
            self.store, memory_id=original["memory_id"], claim_id="c-old",
            expected_state_version=version,
        )

        revision_event = build_revision_proposal_event(
            event_id="evt-b-p2", proposal_id="p2",
            occurred_at="2026-11-20T09:00:00+00:00",
            claims=[claim("c-new", "quiet corner", "evt-b-obs2")],
            origin={"component": "test.builder", "version": "0.1"},
            based_on_state_version=version,
            revises_memory_id=original["memory_id"],
            revises_claim_id="c-old",
            revises_claim_digest=resolved["claim_digest"],
        )
        self.store.submit_event(revision_event)
        result = self.store.evaluate_proposal("p2")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.store.get_memories()[1]["revises"]["claim_id"], "c-old")

    def _proposal_for_builder(self, event_id, proposal_id, claims, version):
        return CognitiveEvent(
            event_id=event_id, occurred_at="2026-11-20T09:00:00+00:00",
            correlation_id=f"c-{proposal_id}", event_type=GROUNDED_PROPOSAL_EVENT,
            source="test.builder",
            payload={
                "proposal_id": proposal_id, "memory_kind": "episodic_candidate",
                "claims": claims, "origin": {"component": "test.builder", "version": "0.1"},
                "based_on": {"state_version": version}, "operation": "create",
            },
        )
