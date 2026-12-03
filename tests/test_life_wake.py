"""Tests for wake opportunities (Stage D)."""

from __future__ import annotations

import unittest

from core.life_engine.wake import (
    WakeError, WakeOpportunity,
    create_wake_opportunity, default_disposition,
)


class WakeOpportunityTests(unittest.TestCase):
    def test_empty_snapshot_is_wake_with_no_action(self):
        wake = create_wake_opportunity(
            {"state_version": 0, "signals": [], "goals": []},
            origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00",
        )
        self.assertFalse(wake.has_actionable_state)
        self.assertEqual(default_disposition(wake), "no_op")
        payload = wake.payload()
        self.assertFalse(payload["is_activity"])
        self.assertFalse(payload["is_diary_entry"])

    def test_actionable_signal_detected(self):
        wake = create_wake_opportunity(
            {"state_version": 3, "signals": [
                {"signal_id": "s1", "kind": "need", "status": "active"},
                {"signal_id": "s2", "kind": "commitment", "status": "active"},
            ], "goals": []},
            origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00",
        )
        self.assertTrue(wake.has_actionable_state)
        self.assertEqual(wake.actionable_signal_ids, ("s1",))

    def test_actionable_goal_detected(self):
        wake = create_wake_opportunity(
            {"state_version": 1, "signals": [], "goals": [
                {"goal_id": "g1", "status": "candidate"},
                {"goal_id": "g2", "status": "satisfied"},
            ]},
            origin="internal_impulse", occurred_at="2026-12-04T10:00:00+00:00",
        )
        self.assertEqual(wake.actionable_goal_ids, ("g1",))

    def test_inactive_signals_not_actionable(self):
        wake = create_wake_opportunity(
            {"state_version": 1, "signals": [
                {"signal_id": "s1", "kind": "need", "status": "paused"},
            ], "goals": []},
            origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00",
        )
        self.assertFalse(wake.has_actionable_state)

    def test_default_is_always_no_op(self):
        wake = create_wake_opportunity(
            {"state_version": 1, "signals": [
                {"signal_id": "s1", "kind": "need", "status": "active"},
            ], "goals": []},
            origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00",
        )
        # Even with actionable state, no-op is the safe default.
        self.assertEqual(default_disposition(wake), "no_op")

    def test_bad_input_rejected(self):
        with self.assertRaises(WakeError):
            create_wake_opportunity({}, origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00").payload() if False else create_wake_opportunity(
                {"state_version": 0}, origin="invented", occurred_at="2026-12-04T10:00:00+00:00")
        with self.assertRaises(WakeError):
            create_wake_opportunity({"state_version": -1}, origin="timer_probe", occurred_at="x")
        with self.assertRaises(WakeError):
            create_wake_opportunity({"state_version": 0, "signals": "not a list"}, origin="timer_probe", occurred_at="x")


if __name__ == "__main__":
    unittest.main()
