"""Tests for ADR 0005 stage-1 fade evaluation."""

from __future__ import annotations

import unittest

from core.csd.forgetting import (
    ForgettingEvaluatorError,
    SalienceSignals,
    evaluate_fade,
    signals_from_mapping,
)


NOW = "2026-12-31T00:00:00+00:00"


class ForgettingTests(unittest.TestCase):
    def test_fades_when_both_signals_hold(self):
        signals = SalienceSignals(
            importance_weight=0.1,
            last_referenced_at="2026-09-01T00:00:00+00:00",
        )
        decision = evaluate_fade(
            signals, now=NOW, importance_threshold=0.3, min_idle_days=60
        )
        self.assertTrue(decision.faded)
        self.assertEqual(decision.reasons, ())

    def test_does_not_fade_on_high_importance_even_if_old(self):
        signals = SalienceSignals(
            importance_weight=0.9,
            last_referenced_at="2026-01-01T00:00:00+00:00",
        )
        decision = evaluate_fade(
            signals, now=NOW, importance_threshold=0.3, min_idle_days=60
        )
        self.assertFalse(decision.faded)
        self.assertIn("importance above threshold", decision.reasons)

    def test_does_not_fade_on_recent_reference_even_if_low_weight(self):
        signals = SalienceSignals(
            importance_weight=0.05,
            last_referenced_at="2026-12-30T00:00:00+00:00",
        )
        decision = evaluate_fade(
            signals, now=NOW, importance_threshold=0.3, min_idle_days=60
        )
        self.assertFalse(decision.faded)
        self.assertIn("recently referenced", decision.reasons)

    def test_protected_memory_never_fades(self):
        signals = SalienceSignals(
            importance_weight=0.0,
            last_referenced_at="2026-01-01T00:00:00+00:00",
        )
        decision = evaluate_fade(
            signals, now=NOW, importance_threshold=0.5, min_idle_days=1,
            protected_memory_ids=frozenset({"correction-chain-memory"}),
            memory_id="correction-chain-memory",
        )
        self.assertFalse(decision.faded)
        self.assertIn("protected memory", decision.reasons)

    def test_rejects_naive_timestamp(self):
        with self.assertRaises(ForgettingEvaluatorError):
            SalienceSignals(
                importance_weight=0.1,
                last_referenced_at="2026-09-01T00:00:00",
            )

    def test_rejects_out_of_range_weight(self):
        with self.assertRaises(ForgettingEvaluatorError):
            SalienceSignals(
                importance_weight=1.5,
                last_referenced_at="2026-09-01T00:00:00+00:00",
            )

    def test_rejects_bad_threshold(self):
        signals = SalienceSignals(
            importance_weight=0.1,
            last_referenced_at="2026-09-01T00:00:00+00:00",
        )
        with self.assertRaises(ForgettingEvaluatorError):
            evaluate_fade(signals, now=NOW, importance_threshold=-1, min_idle_days=60)

    def test_signals_from_mapping_fails_closed(self):
        with self.assertRaises(ForgettingEvaluatorError):
            signals_from_mapping({"memory_kind": "episodic_candidate"})


if __name__ == "__main__":
    unittest.main()


class ForgettingBoundaryTests(unittest.TestCase):
    def test_exactly_at_threshold_and_duration_fades(self):
        signals = SalienceSignals(0.3, "2026-07-04T00:00:00+00:00")
        decision = evaluate_fade(
            signals, now="2026-12-31T00:00:00+00:00",
            importance_threshold=0.3, min_idle_days=180,
        )
        self.assertTrue(decision.faded)

    def test_one_day_short_of_duration_does_not_fade(self):
        signals = SalienceSignals(0.1, "2026-07-05T00:00:00+00:00")
        decision = evaluate_fade(
            signals, now="2026-12-31T00:00:00+00:00",
            importance_threshold=0.3, min_idle_days=180,
        )
        self.assertFalse(decision.faded)

    def test_weight_just_above_threshold_does_not_fade(self):
        signals = SalienceSignals(0.31, "2026-01-01T00:00:00+00:00")
        decision = evaluate_fade(
            signals, now=NOW, importance_threshold=0.3, min_idle_days=60
        )
        self.assertFalse(decision.faded)

    def test_signals_from_mapping_preserves_kind(self):
        s = signals_from_mapping({
            "importance_weight": 0.2,
            "last_referenced_at": "2026-01-01T00:00:00+00:00",
            "memory_kind": "preference_candidate",
        })
        self.assertEqual(s.memory_kind, "preference_candidate")
