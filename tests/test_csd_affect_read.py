"""Integration tests for get_affect_and_drives() over authoritative signals."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd.cognitive import CognitiveEvent, CognitiveMemoryStore
from core.csd.motivation import INTERACTION_EVENT, MOTIVATION_PROPOSAL_EVENT
from tests.test_csd_goals import add_internal_signal


def envelope(event_id, event_type, source, payload, at="2026-12-04T10:00:00+00:00"):
    return CognitiveEvent(
        event_id=event_id, occurred_at=at, correlation_id=f"test:{event_id}",
        event_type=event_type, source=source, payload=payload,
    )


def affect_interaction(interaction_id, subject, at):
    """An affect_observation evidence event (internal_state origin)."""
    return envelope(
        interaction_id, INTERACTION_EVENT, "interaction-adapter:test", {
            "encounter_id": f"enc-{interaction_id}", "subject_ref": subject,
            "evidence_kind": "affect_observation", "origin": "internal_state",
            "context": "observed internal state", "meaningful_alternatives": False,
            "choice_set_refs": [], "selected_ref": None,
            "origin_event_id": None, "related_event_id": None,
            "adapter": {"component": "test", "version": "0.1"},
            "session_scope": "test",
        }, at=at,
    )


def signal_proposal(proposal_id, signal_id, kind, subject, evidence, based_on, at):
    return envelope(
        f"evt-mot-{proposal_id}", MOTIVATION_PROPOSAL_EVENT, "motivation-proposal:test", {
            "proposal_id": proposal_id, "operation": "create", "kind": kind,
            "subject_ref": subject, "scope": "general",
            "statement": f"current {kind} about {subject}",
            "supporting_event_ids": evidence, "counter_evidence_event_ids": [],
            "new_signal_id": signal_id, "target_signal_id": None,
            "target_signal_version": None, "requested_interest_stage": None,
            "rationale": "observed", "origin": {"component": "test", "version": "0.1"},
            "based_on": {"state_version": based_on},
        }, at=at,
    )


class AffectReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "affect.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_empty_state(self):
        snap = self.store.get_affect_and_drives()
        self.assertEqual(snap["affect"], [])
        self.assertEqual(snap["drives"], [])
        self.assertEqual(snap["stable_tendencies"], [])
        self.assertTrue(snap["affect_is_transient"])

    def test_affect_signal_appears_in_affect_group(self):
        self.store.submit_event(affect_interaction("evt-aff-1", "topic:calm", "2026-12-04T10:00:00+00:00"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(signal_proposal(
            "aff-1", "signal-aff-1", "affect", "topic:calm", ["evt-aff-1"], version,
            "2026-12-04T10:01:00+00:00",
        ))
        result = self.store.evaluate_motivation_proposal("aff-1")
        self.assertEqual(result["status"], "accepted", result)

        snap = self.store.get_affect_and_drives()
        self.assertEqual([a["signal_id"] for a in snap["affect"]], ["signal-aff-1"])
        self.assertEqual(snap["drives"], [])
        self.assertTrue(snap["affect_is_transient"])

    def test_interest_goes_to_stable_group(self):
        add_internal_signal(self.store, suffix="interest-read")
        snap = self.store.get_affect_and_drives()
        self.assertEqual([s["signal_id"] for s in snap["stable_tendencies"]], ["signal-interest-read"])
        self.assertEqual(snap["affect"], [])

    def test_source_version_matches_state(self):
        add_internal_signal(self.store, suffix="ver")
        snap = self.store.get_affect_and_drives()
        self.assertEqual(snap["source_version"], self.store.get_state_snapshot()["state_version"])

    def test_life_snapshot_fields_unchanged(self):
        add_internal_signal(self.store, suffix="life")
        self.assertEqual(
            set(self.store.get_life_signal_snapshot()),
            {"state_version", "signals", "goals"},
        )


if __name__ == "__main__":
    unittest.main()
