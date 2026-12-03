"""Integration tests: wake wired into LifeEngine, backward compatible."""

from __future__ import annotations

import unittest

from core.life_engine import LifeEngine, WakeConsideration
from core.life_engine.contracts import (
    ChoiceProposal, DeliberationProposal, LifeSnapshot, MotivationSignal,
)
from core.life_engine.diary import create_intention, scheduled_wake_has_no_diary
from tests.test_life_engine import FakeDeliberator, FakeReader, FakeSink


def empty_snapshot(version=0):
    return LifeSnapshot(
        state_version=version, signals=(), goals=(), activity_options=(),
    )


def clean_proposal(snap):
    return DeliberationProposal(
        based_on_state_version=snap.state_version,
        goal_proposals=(),
        choice=ChoiceProposal(disposition="no_op", rationale="nothing to do"),
    )


def need_snapshot(version=1):
    signal = MotivationSignal(
        signal_id="need-1", signal_version=1, kind="need",
        subject_ref="topic:x", scope="general", active=True,
        origin_class="internally_initiated", description="a need",
        supporting_event_ids=("evt-1",), interest_stage=None,
    )
    return LifeSnapshot(
        state_version=version, signals=(signal,), goals=(), activity_options=(),
    )


class LifeEngineWakeTests(unittest.TestCase):
    def test_timer_wake_with_nothing_actionable_is_noop_without_deliberator(self):
        reader = FakeReader(empty_snapshot())
        deliberator = FakeDeliberator(clean_proposal(empty_snapshot()))
        sink = FakeSink()
        result = LifeEngine(reader, deliberator, sink).consider_after_wake(
            origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00"
        )
        self.assertEqual(result.outcome, "no_op")
        self.assertFalse(result.deliberated)
        self.assertEqual(deliberator.calls, 0)
        self.assertEqual(sink.calls, [])
        self.assertEqual(result.wake.origin, "timer_probe")
        self.assertTrue(result.payload()["wake"]["is_diary_entry"] is False)

    def test_wake_no_diary_guarantee(self):
        result = LifeEngine(
            FakeReader(empty_snapshot()), FakeDeliberator(), FakeSink()
        ).consider_after_wake(origin="timer_probe", occurred_at="2026-12-04T10:00:00+00:00")
        self.assertTrue(scheduled_wake_has_no_diary(result.payload()["wake"], []))

    def test_actionable_state_delegates_to_deliberator(self):
        snap = need_snapshot()
        reader = FakeReader(snap)
        deliberator = FakeDeliberator(clean_proposal(snap))
        sink = FakeSink()
        result = LifeEngine(reader, deliberator, sink).consider_after_wake(
            origin="internal_impulse", occurred_at="2026-12-04T11:00:00+00:00"
        )
        self.assertEqual(result.outcome, "submitted")
        self.assertTrue(result.deliberated)
        self.assertEqual(deliberator.calls, 1)
        self.assertEqual(len(sink.calls), 1)
        self.assertEqual(result.wake.origin, "internal_impulse")
        self.assertTrue(result.wake.has_actionable_state)

    def test_deliberator_error_is_recorded_not_retried(self):
        snap = need_snapshot()
        reader = FakeReader(snap)
        deliberator = FakeDeliberator(error=RuntimeError("boom"))
        sink = FakeSink()
        result = LifeEngine(reader, deliberator, sink).consider_after_wake(
            origin="external_event", occurred_at="2026-12-04T12:00:00+00:00"
        )
        self.assertEqual(result.outcome, "error")
        self.assertIn("boom", result.error)
        self.assertEqual(deliberator.calls, 1)
        self.assertEqual(sink.calls, [])

    def test_original_consider_unchanged(self):
        # The legacy consider() path still works (backward compatibility).
        snap = need_snapshot()
        sink = FakeSink()
        LifeEngine(FakeReader(snap), FakeDeliberator(clean_proposal(snap)), sink).consider()
        self.assertEqual(len(sink.calls), 1)


if __name__ == "__main__":
    unittest.main()
