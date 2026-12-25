"""Integration tests for the CSD goal terminal-outcome event family."""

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
from core.csd.goal_terminal_revision import (
    GOAL_TERMINAL_DECISION_EVENT,
    GOAL_TERMINAL_PROPOSAL_EVENT,
)
from tests.test_csd_goals import add_internal_signal, goal_event


def envelope(event_id, event_type, source, payload, at="2026-12-03T10:00:00+00:00"):
    return CognitiveEvent(
        event_id=event_id, occurred_at=at, correlation_id=f"test:{event_id}",
        event_type=event_type, source=source, payload=payload,
    )


def resolution_evidence(event_id, subject="topic:test"):
    return envelope(
        event_id, "experience.interaction_choice_recorded.v1",
        "interaction-adapter:test", {
            "encounter_id": f"enc-{event_id}", "subject_ref": subject,
            "evidence_kind": "resolution", "origin": "internal_state",
            "context": "goal outcome confirmed", "meaningful_alternatives": False,
            "choice_set_refs": [], "selected_ref": None,
            "origin_event_id": None, "related_event_id": None,
            "adapter": {"component": "test", "version": "0.1"},
            "session_scope": "test",
        },
    )


def terminal_proposal(proposal_id, goal_id, goal_version, evidence, action, based_on,
                      *, successor=None, statement=None, scope=None):
    return envelope(
        f"evt-term-{proposal_id}", GOAL_TERMINAL_PROPOSAL_EVENT,
        "goal-terminal-proposal:test", {
            "proposal_id": proposal_id, "target_goal_id": goal_id,
            "expected_goal_version": goal_version, "action": action,
            "statement": statement, "scope": scope, "successor_goal_id": successor,
            "evidence_event_ids": evidence, "reason": "outcome evidence confirms end state",
            "origin": {"component": "test", "version": "0.1"},
            "based_on": {"state_version": based_on},
        },
    )


class GoalTerminalRevisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "gt.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _make_candidate_goal(self):
        signal_id = add_internal_signal(self.store, suffix="goalterm")
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(goal_event("gt-batch", [signal_id], state_version=version))
        self.store.evaluate_goal_batch_proposal("gt-batch")
        goal = self.store.get_goals()[0]
        return goal["goal_id"], goal["goal_version"]

    def test_satisfied_decision_and_read(self):
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-res-1"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "p1", goal_id, goal_version, ["evt-res-1"], "satisfied", version
        ))
        result = self.store.evaluate_goal_terminal_proposal("p1")
        self.assertEqual(result["status"], "accepted", result)
        outcomes = self.store.get_goal_outcomes()
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["status"], "satisfied")
        self.assertEqual(outcomes[0]["goal_id"], goal_id)
        # The originating goal projection is NOT mutated (separate family).
        self.assertEqual(self.store.get_goal(goal_id)["status"], "candidate")

    def test_abandoned_without_evidence_rejected(self):
        goal_id, goal_version = self._make_candidate_goal()
        version = self.store.get_state_snapshot()["state_version"]
        # no evidence events -> proposal validation rejects at submit
        with self.assertRaises(ValueError):
            self.store.submit_event(terminal_proposal(
                "p1", goal_id, goal_version, [], "abandoned", version
            ))

    def test_superseded_requires_successor(self):
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-res-2"))
        version = self.store.get_state_snapshot()["state_version"]
        with self.assertRaises(ValueError):
            self.store.submit_event(terminal_proposal(
                "p1", goal_id, goal_version, ["evt-res-2"], "superseded", version
            ))

    def test_revision_keeps_history(self):
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-res-3"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "p1", goal_id, goal_version, ["evt-res-3"], "revision", version,
            scope="narrowed scope",
        ))
        result = self.store.evaluate_goal_terminal_proposal("p1")
        self.assertEqual(result["status"], "accepted", result)
        versions = self.store._db.execute(
            "SELECT outcome_version FROM goal_terminal_outcomes WHERE outcome_id=? ORDER BY outcome_version",
            (goal_id,),
        ).fetchall()
        self.assertEqual([v[0] for v in versions], [2])  # current goal v1 -> outcome v2
        self.assertEqual(self.store.get_goal_outcome(goal_id)["scope"], "narrowed scope")

    def test_recovery_rebuilds_goal_terminal_projection(self):
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-res-4"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "p1", goal_id, goal_version, ["evt-res-4"], "satisfied", version
        ))
        self.store.evaluate_goal_terminal_proposal("p1")
        before = self.store.get_goal_outcomes()
        report = self.store.recover()
        after = self.store.get_goal_outcomes()
        self.assertEqual(before, after)
        self.assertGreaterEqual(report["goal_terminal_outcomes"], 1)
        # The test's real event history must populate goal_terminal_current, so
        # the count assertion below is not vacuous on an empty table.
        actual_current = self.store._db.execute(
            "SELECT COUNT(*) FROM goal_terminal_current"
        ).fetchone()[0]
        self.assertGreaterEqual(actual_current, 1)
        self.assertEqual(report["goal_terminal_current"], actual_current)


class GoalTerminalCurrentProjectionConsistencyTests(unittest.TestCase):
    """The current goal_terminal_current table must be reconciled with event history."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "gt_current.sqlite3")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _make_candidate_goal(self):
        signal_id = add_internal_signal(self.store, suffix="gtcur")
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(goal_event("gtcur-batch", [signal_id], state_version=version))
        self.store.evaluate_goal_batch_proposal("gtcur-batch")
        goal = self.store.get_goals()[0]
        return goal["goal_id"], goal["goal_version"]

    def _accept_one(self):
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-gtcur-res-1"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "gtcur-p1", goal_id, goal_version, ["evt-gtcur-res-1"], "satisfied", version,
        ))
        result = self.store.evaluate_goal_terminal_proposal("gtcur-p1")
        self.assertEqual(result["status"], "accepted", result)

    def test_empty_store_is_consistent(self):
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])

    def test_normal_state_passes(self):
        self._accept_one()
        snap = self.store.get_state_snapshot()
        self.assertTrue(snap["goal_terminal_projection_consistent"], snap)
        self.assertTrue(snap["projection_consistent"])

    def test_current_table_only_tamper_is_detected(self):
        self._accept_one()
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_json FROM goal_terminal_current LIMIT 1"
        ).fetchone()
        bad = json.loads(row["outcome_json"])
        bad["status"] = "abandoned"
        self.store._db.execute(
            "UPDATE goal_terminal_current SET outcome_json=? WHERE outcome_id=?",
            (json.dumps(bad), row["outcome_id"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_goal_outcomes()

    def test_current_table_pointing_at_missing_version_is_detected(self):
        self._accept_one()
        self.store._db.execute(
            "UPDATE goal_terminal_current SET outcome_version=99"
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_missing_current_row_is_detected(self):
        self._accept_one()
        self.store._db.execute("DELETE FROM goal_terminal_current")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_current_table_rollback_to_older_version_is_detected(self):
        """If the outcomes history gains an older version for the same goal,
        the current table must still point at the event-derived LATEST one.

        Note: through the public API a goal reaches at most one accepted
        terminal outcome version (next_version is always goals.goal_version+1
        and the goals projection is not mutated by the terminal family), so a
        two-version rollback can only be simulated here by adding the older
        version to the event-derived expected set. The key assertion is that a
        current row pointing at a non-latest version is rejected.
        """
        goal_id, goal_version = self._make_candidate_goal()
        self.store.submit_event(resolution_evidence("evt-gtcur-res-3"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "gtcur-p3", goal_id, goal_version, ["evt-gtcur-res-3"], "satisfied", version,
        ))
        self.assertEqual(self.store.evaluate_goal_terminal_proposal("gtcur-p3")["status"], "accepted")
        latest = self.store._db.execute(
            "SELECT outcome_version FROM goal_terminal_current WHERE outcome_id=?", (goal_id,)
        ).fetchone()["outcome_version"]
        # Point the current table at an older, non-existent version.
        self.store._db.execute(
            "UPDATE goal_terminal_current SET outcome_version=? WHERE outcome_id=?",
            (int(latest) - 1, goal_id),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

    def test_goal_terminal_outcome_decision_event_id_tamper_is_detected(self):
        """Only goal_terminal_outcomes.decision_event_id is changed."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_version FROM goal_terminal_outcomes LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE goal_terminal_outcomes SET decision_event_id=? "
            "WHERE outcome_id=? AND outcome_version=?",
            ("csd-goal-terminal-decision:tampered",
             row["outcome_id"], row["outcome_version"]),
        )
        changed = self.store._db.execute(
            "SELECT decision_event_id FROM goal_terminal_outcomes "
            "WHERE outcome_id=? AND outcome_version=?",
            (row["outcome_id"], row["outcome_version"]),
        ).fetchone()
        self.assertEqual(changed["decision_event_id"], "csd-goal-terminal-decision:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_goal_outcomes()

    def test_goal_terminal_outcome_transition_id_tamper_is_detected(self):
        """Only goal_terminal_outcomes.transition_id is changed."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_version FROM goal_terminal_outcomes LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE goal_terminal_outcomes SET transition_id=? "
            "WHERE outcome_id=? AND outcome_version=?",
            ("csd-goal-terminal-transition:tampered",
             row["outcome_id"], row["outcome_version"]),
        )
        changed = self.store._db.execute(
            "SELECT transition_id FROM goal_terminal_outcomes "
            "WHERE outcome_id=? AND outcome_version=?",
            (row["outcome_id"], row["outcome_version"]),
        ).fetchone()
        self.assertEqual(changed["transition_id"], "csd-goal-terminal-transition:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_goal_outcomes()

    def test_goal_terminal_current_decision_event_id_tamper_is_detected(self):
        """Only goal_terminal_current.decision_event_id is changed."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id FROM goal_terminal_current LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE goal_terminal_current SET decision_event_id=? WHERE outcome_id=?",
            ("csd-goal-terminal-decision:tampered", row["outcome_id"]),
        )
        changed = self.store._db.execute(
            "SELECT decision_event_id FROM goal_terminal_current WHERE outcome_id=?",
            (row["outcome_id"],),
        ).fetchone()
        self.assertEqual(changed["decision_event_id"], "csd-goal-terminal-decision:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_goal_outcomes()

    def test_goal_terminal_current_transition_id_tamper_is_detected(self):
        """Only goal_terminal_current.transition_id is changed."""
        self._accept_one()
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id FROM goal_terminal_current LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE goal_terminal_current SET transition_id=? WHERE outcome_id=?",
            ("csd-goal-terminal-transition:tampered", row["outcome_id"]),
        )
        changed = self.store._db.execute(
            "SELECT transition_id FROM goal_terminal_current WHERE outcome_id=?",
            (row["outcome_id"],),
        ).fetchone()
        self.assertEqual(changed["transition_id"], "csd-goal-terminal-transition:tampered")
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])
        with self.assertRaises(CognitiveIntegrityError):
            self.store.get_goal_outcomes()

    def test_recovery_repairs_current_table_tamper(self):
        self._accept_one()
        expected = self.store.get_goal_outcomes()
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_json FROM goal_terminal_current LIMIT 1"
        ).fetchone()
        bad = json.loads(row["outcome_json"])
        bad["status"] = "TAMPERED"
        self.store._db.execute(
            "UPDATE goal_terminal_current SET outcome_json=? WHERE outcome_id=?",
            (json.dumps(bad), row["outcome_id"]),
        )
        self.assertFalse(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        self.store.recover()
        self.assertTrue(self.store.get_state_snapshot()["goal_terminal_projection_consistent"])
        self.assertEqual(self.store.get_goal_outcomes(), expected)


if __name__ == "__main__":
    unittest.main()
