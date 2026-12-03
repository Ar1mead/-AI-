"""Integration tests for the CSD preference revision event family."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd.cognitive import CognitiveEvent, CognitiveMemoryStore
from core.csd.preference_revision import (
    PREFERENCE_DECISION_EVENT,
    PREFERENCE_PROPOSAL_EVENT,
)


def envelope(event_id, event_type, source, payload, at="2026-12-03T10:00:00+00:00"):
    return CognitiveEvent(
        event_id=event_id, occurred_at=at, correlation_id=f"test:{event_id}",
        event_type=event_type, source=source, payload=payload,
    )


def interaction(encounter, at="2026-12-03T10:00:00+00:00"):
    return envelope(
        f"evt-{encounter}", "experience.interaction_choice_recorded.v1",
        "interaction-adapter:test", {
            "encounter_id": encounter, "subject_ref": "topic:seating",
            "evidence_kind": "voluntary_selection", "origin": "internal_state",
            "context": "local test context", "meaningful_alternatives": True,
            "choice_set_refs": ["a", "b"], "selected_ref": "a",
            "origin_event_id": None, "related_event_id": None,
            "adapter": {"component": "test", "version": "0.1"},
            "session_scope": "session:test",
        }, at=at,
    )


def proposal(proposal_id, state_id, support, *, action="propose", target=None, based_on=0):
    return envelope(
        f"evt-prop-{proposal_id}", PREFERENCE_PROPOSAL_EVENT,
        "preference-proposal:test", {
            "proposal_id": proposal_id, "owner": "user_preference",
            "domain": "dining_environment", "action": action,
            "statement": "User prefers quiet corner seats", "scope": "cafes",
            "confidence_delta": 0.0,
            "target_state_id": target, "new_state_id": state_id,
            "support_event_ids": support, "counter_event_ids": [],
            "direct_correction": False, "reason": "two independent visits",
            "origin": {"component": "test", "version": "0.1"},
            "based_on": {"state_version": based_on},
        },
    )


class PreferenceRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "pref.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _submit_evidence(self, n=2):
        for i in range(n):
            self.store.submit_event(interaction(f"enc-{i}", at=f"2026-12-03T1{i}:00:00+00:00"))

    def test_proposal_decision_and_read(self):
        self._submit_evidence(2)
        self.store.submit_event(proposal("p1", "state-1", ["evt-enc-0", "evt-enc-1"], based_on=0))
        result = self.store.evaluate_preference_proposal("p1")
        self.assertEqual(result["status"], "accepted", result)
        prefs = self.store.get_preferences()
        self.assertEqual(len(prefs), 1)
        self.assertEqual(prefs[0]["statement"], "User prefers quiet corner seats")
        self.assertEqual(prefs[0]["version"], 1)

    def test_single_evidence_rejected_as_tentative(self):
        self._submit_evidence(1)
        self.store.submit_event(proposal("p1", "state-1", ["evt-enc-0"], based_on=0))
        result = self.store.evaluate_preference_proposal("p1")
        self.assertEqual(result["status"], "needs_more_evidence", result)
        self.assertEqual(self.store.get_preferences(), [])

    def test_revision_applies_and_keeps_history(self):
        self._submit_evidence(2)
        self.store.submit_event(proposal("p1", "state-1", ["evt-enc-0", "evt-enc-1"], based_on=0))
        self.store.evaluate_preference_proposal("p1")

        # a revision proposal referencing the accepted state and NEW evidence
        self.store.submit_event(interaction("enc-2", at="2026-12-03T12:00:00+00:00"))
        self.store.submit_event(interaction("enc-3", at="2026-12-03T13:00:00+00:00"))
        rev = envelope(
            "evt-prop-p2", PREFERENCE_PROPOSAL_EVENT, "preference-proposal:test", {
                "proposal_id": "p2", "owner": "user_preference",
                "domain": "dining_environment", "action": "narrow",
                "statement": "User prefers quiet corner seats", "scope": "weekday cafes",
                "confidence_delta": 0.0, "target_state_id": "state-1", "new_state_id": None,
                "support_event_ids": ["evt-enc-2", "evt-enc-3"], "counter_event_ids": [],
                "direct_correction": False, "reason": "narrow scope",
                "origin": {"component": "test", "version": "0.1"},
                "based_on": {"state_version": 1},
            },
        )
        self.store.submit_event(rev)
        result = self.store.evaluate_preference_proposal("p2")
        self.assertEqual(result["status"], "accepted", result)
        versions = self.store._db.execute(
            "SELECT state_version FROM preference_versions WHERE state_id='state-1' ORDER BY state_version"
        ).fetchall()
        self.assertEqual([v[0] for v in versions], [1, 2])
        current = self.store.get_preference("state-1")
        self.assertEqual(current["scope"], "weekday cafes")
        self.assertEqual(current["version"], 2)

    def test_recovery_rebuilds_preference_projection(self):
        self._submit_evidence(2)
        self.store.submit_event(proposal("p1", "state-1", ["evt-enc-0", "evt-enc-1"], based_on=0))
        self.store.evaluate_preference_proposal("p1")
        before = self.store.get_preferences()
        report = self.store.recover()
        after = self.store.get_preferences()
        self.assertEqual(before, after)
        self.assertGreaterEqual(report["preference_versions"], 1)

    def test_decision_payload_is_immutable(self):
        self._submit_evidence(2)
        self.store.submit_event(proposal("p1", "state-1", ["evt-enc-0", "evt-enc-1"], based_on=0))
        self.store.evaluate_preference_proposal("p1")
        # The durable event store forbids payload mutation at the DB level.
        decision = self.store._db.execute(
            "SELECT event_id,payload_ref FROM events WHERE event_type=?",
            (PREFERENCE_DECISION_EVENT,),
        ).fetchone()
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._db.execute(
                "UPDATE payloads SET payload_json='{}' WHERE payload_ref=?",
                (decision["payload_ref"],),
            )
        self.store._db.rollback()
        # Decision remains readable after the rejected tamper attempt.
        record = self.store.get_event(decision["event_id"])
        self.assertEqual(record["event_type"], PREFERENCE_DECISION_EVENT)


if __name__ == "__main__":
    unittest.main()
