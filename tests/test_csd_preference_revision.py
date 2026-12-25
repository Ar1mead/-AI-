"""Integration tests for the CSD preference revision event family."""

from __future__ import annotations

from pathlib import Path
import json
import tempfile
import unittest

from core.csd.cognitive import (
    CognitiveEvent,
    CognitiveIntegrityError,
    CognitiveMemoryStore,
)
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


class PreferenceCurrentProjectionConsistencyTests(unittest.TestCase):
    """The current preferences table must be reconciled with event history.

    Checking only preference_versions leaves a current-only tamper or a
    rollback of the current table invisible to projection_consistent.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "pref_current.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _accept_one(self):
        for i in range(2):
            self.store.submit_event(interaction(f"cc-enc-{i}", at=f"2026-12-03T1{i}:00:00+00:00"))
        self.store.submit_event(proposal(
            "cc-p1", "state-cc", ["evt-cc-enc-0", "evt-cc-enc-1"], based_on=0,
        ))
        result = self.store.evaluate_preference_proposal("cc-p1")
        self.assertEqual(result["status"], "accepted", result)

    def test_empty_store_is_consistent(self):
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])

    def test_normal_state_passes(self):
        self._accept_one()
        snap = self.store.get_state_snapshot()
        self.assertTrue(snap["preference_projection_consistent"], snap)
        self.assertTrue(snap["projection_consistent"])

    def test_current_table_only_tamper_is_detected(self):
        self._accept_one()
        row = self.store._db.execute(
            "SELECT state_id, state_json FROM preferences LIMIT 1"
        ).fetchone()
        bad = json.loads(row["state_json"])
        bad["statement"] = "User prefers loud middle seats"
        self.store._db.execute(
            "UPDATE preferences SET state_json=? WHERE state_id=?",
            (json.dumps(bad), row["state_id"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_preferences()

    def test_current_table_rollback_to_older_version_is_detected(self):
        """A v2 revision accepted, then current table points back at v1."""
        self._accept_one()
        self.store.submit_event(interaction("cc-enc-3", at="2026-12-03T12:00:00+00:00"))
        self.store.submit_event(interaction("cc-enc-4", at="2026-12-03T13:00:00+00:00"))
        rev = envelope(
            "evt-cc-prop-p2", PREFERENCE_PROPOSAL_EVENT, "preference-proposal:test", {
                "proposal_id": "cc-p2", "owner": "user_preference",
                "domain": "dining_environment", "action": "narrow",
                "statement": "User prefers quiet corner seats", "scope": "weekday cafes",
                "confidence_delta": 0.0, "target_state_id": "state-cc", "new_state_id": None,
                "support_event_ids": ["evt-cc-enc-3", "evt-cc-enc-4"], "counter_event_ids": [],
                "direct_correction": False, "reason": "narrow scope",
                "origin": {"component": "test", "version": "0.1"},
                "based_on": {"state_version": self.store.get_state_snapshot()["state_version"]},
            },
        )
        self.store.submit_event(rev)
        result = self.store.evaluate_preference_proposal("cc-p2")
        self.assertEqual(result["status"], "accepted", result)
        versions = self.store._db.execute(
            "SELECT state_version, state_json, decision_event_id, transition_id "
            "FROM preference_versions WHERE state_id='state-cc' ORDER BY state_version"
        ).fetchall()
        self.assertEqual([v["state_version"] for v in versions], [1, 2])
        v1 = versions[0]
        self.store._db.execute(
            "UPDATE preferences SET state_version=?,state_json=?,decision_event_id=?,transition_id=? "
            "WHERE state_id='state-cc'",
            (v1["state_version"], v1["state_json"], v1["decision_event_id"], v1["transition_id"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_current_table_pointing_at_missing_version_is_detected(self):
        self._accept_one()
        self.store._db.execute(
            "UPDATE preferences SET state_version=99 WHERE state_id='state-cc'"
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_missing_current_row_is_detected(self):
        self._accept_one()
        self.store._db.execute("DELETE FROM preferences")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_preference_version_decision_event_id_tamper_is_detected(self):
        """Only preference_versions.decision_event_id is changed; every other
        field stays untouched. The projection check must still fail."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id, state_version FROM preference_versions LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE preference_versions SET decision_event_id=? WHERE state_id=? AND state_version=?",
            ("csd-preference-decision:tampered", row["state_id"], row["state_version"]),
        )
        # Confirm the tamper changed ONLY the target column.
        changed = self.store._db.execute(
            "SELECT state_id,state_version,decision_event_id,transition_id,state_json "
            "FROM preference_versions WHERE state_id=? AND state_version=?",
            (row["state_id"], row["state_version"]),
        ).fetchone()
        self.assertEqual(changed["decision_event_id"], "csd-preference-decision:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_preferences()

    def test_preference_version_transition_id_tamper_is_detected(self):
        """Only preference_versions.transition_id is changed."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id, state_version FROM preference_versions LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE preference_versions SET transition_id=? WHERE state_id=? AND state_version=?",
            ("csd-preference-transition:tampered", row["state_id"], row["state_version"]),
        )
        changed = self.store._db.execute(
            "SELECT decision_event_id,transition_id FROM preference_versions "
            "WHERE state_id=? AND state_version=?",
            (row["state_id"], row["state_version"]),
        ).fetchone()
        self.assertEqual(changed["transition_id"], "csd-preference-transition:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_preferences()

    def test_preferences_current_decision_event_id_tamper_is_detected(self):
        """Only preferences.decision_event_id is changed (current table)."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id FROM preferences LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE preferences SET decision_event_id=? WHERE state_id=?",
            ("csd-preference-decision:tampered", row["state_id"]),
        )
        changed = self.store._db.execute(
            "SELECT decision_event_id FROM preferences WHERE state_id=?",
            (row["state_id"],),
        ).fetchone()
        self.assertEqual(changed["decision_event_id"], "csd-preference-decision:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_preferences()

    def test_preferences_current_transition_id_tamper_is_detected(self):
        """Only preferences.transition_id is changed (current table)."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id FROM preferences LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE preferences SET transition_id=? WHERE state_id=?",
            ("csd-preference-transition:tampered", row["state_id"]),
        )
        changed = self.store._db.execute(
            "SELECT transition_id FROM preferences WHERE state_id=?",
            (row["state_id"],),
        ).fetchone()
        self.assertEqual(changed["transition_id"], "csd-preference-transition:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_preferences()

    def test_recovery_repairs_current_table_tamper(self):
        self._accept_one()
        expected = self.store.get_preferences()
        row = self.store._db.execute(
            "SELECT state_id, state_json FROM preferences LIMIT 1"
        ).fetchone()
        bad = json.loads(row["state_json"])
        bad["statement"] = "TAMPERED"
        self.store._db.execute(
            "UPDATE preferences SET state_json=? WHERE state_id=?",
            (json.dumps(bad), row["state_id"]),
        )
        self.assertFalse(self.store.get_state_snapshot()["preference_projection_consistent"])
        self.store.recover()
        self.assertTrue(self.store.get_state_snapshot()["preference_projection_consistent"])
        self.assertEqual(self.store.get_preferences(), expected)


if __name__ == "__main__":
    unittest.main()
