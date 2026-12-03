"""Tests for self-initiated diary logic (Stage D)."""

from __future__ import annotations

import unittest

from core.life_engine.diary import (
    DiaryError,
    create_intention,
    decide_outcome,
    scheduled_wake_has_no_diary,
)


def intention(sid="i1", source="reflection_desire"):
    return create_intention(
        sid, source=source, reason="unresolved thought", based_on_state_version=3,
        occurred_at="2026-12-04T10:00:00+00:00",
    )


class DiaryTests(unittest.TestCase):
    def test_intention_is_not_entry(self):
        p = intention().payload()
        self.assertFalse(p["is_diary_entry"])
        self.assertFalse(p["auto_converts_to_memory"])

    def test_schedule_cannot_trigger_diary(self):
        with self.assertRaises(DiaryError):
            intention(source="daily_time")
        with self.assertRaises(DiaryError):
            intention(source="session_end")

    def test_four_outcomes(self):
        for outcome, has_content in [
            ("not_begin", False), ("draft", True), ("saved", True), ("discarded", True),
        ]:
            result = decide_outcome(intention(), outcome=outcome,
                                    reason="chosen", has_private_content=has_content)
            self.assertEqual(result.outcome, outcome)
            self.assertFalse(result.converted_to_memory)

    def test_saved_requires_content(self):
        with self.assertRaises(DiaryError):
            decide_outcome(intention(), outcome="saved", reason="x", has_private_content=False)

    def test_scheduled_wake_no_diary(self):
        wake = {"origin": "timer_probe", "has_actionable_state": False}
        self.assertTrue(scheduled_wake_has_no_diary(wake, []))
        # even with an intention present, a bare timer wake still doesn't auto-write
        self.assertFalse(scheduled_wake_has_no_diary(wake, [intention()]))

    def test_non_timer_wake(self):
        wake = {"origin": "internal_impulse"}
        self.assertFalse(scheduled_wake_has_no_diary(wake, []))


if __name__ == "__main__":
    unittest.main()
