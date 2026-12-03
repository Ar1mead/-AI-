"""Tests for the replaceable lifecycle policy (ADR 0006, 0007)."""

from __future__ import annotations

import unittest

from core.csd.forgetting import SalienceSignals
from core.csd.lifecycle_policy import (
    ERASURE_IDLE_DAYS,
    DefaultLifecyclePolicy,
    LifecyclePolicyError,
    group_by_topic,
)


NOW = "2026-12-31T00:00:00+00:00"


class LifecyclePolicyTests(unittest.TestCase):
    def test_default_erasure_duration_is_six_months(self):
        self.assertEqual(ERASURE_IDLE_DAYS, 180)
        policy = DefaultLifecyclePolicy()
        self.assertEqual(policy.erasure_idle_days(), 180)

    def test_policy_can_be_replaced_with_custom_duration(self):
        policy = DefaultLifecyclePolicy(erasure_idle_days_value=30)
        self.assertEqual(policy.erasure_idle_days(), 30)

    def test_should_fade_uses_policy_threshold(self):
        policy = DefaultLifecyclePolicy(importance_threshold=0.3)
        faded = policy.should_fade(
            SalienceSignals(0.1, "2026-01-01T00:00:00+00:00"), now=NOW
        )
        self.assertTrue(faded)

    def test_rejects_invalid_threshold(self):
        with self.assertRaises(LifecyclePolicyError):
            DefaultLifecyclePolicy(importance_threshold=2.0)

    def test_group_by_topic_keeps_every_original(self):
        memories = [
            {"memory_id": "m1", "topic": "seating", "claims": [{"claim_id": "c1"}]},
            {"memory_id": "m2", "topic": "seating", "claims": [{"claim_id": "c2"}]},
            {"memory_id": "m3", "topic": "music", "claims": [{"claim_id": "c3"}]},
            {"memory_id": "m4", "claims": [{"claim_id": "c4"}]},
        ]
        groups = group_by_topic(memories, DefaultLifecyclePolicy())
        self.assertEqual(sorted(groups), ["", "music", "seating"])
        self.assertEqual([m["memory_id"] for m in groups["seating"]], ["m1", "m2"])
        self.assertEqual(len(groups["seating"][0]["claims"]), 1)
        total = sum(len(v) for v in groups.values())
        self.assertEqual(total, 4)

    def test_group_by_topic_does_not_mutate_input(self):
        memories = [{"memory_id": "m1", "topic": "seating"}]
        before = [dict(m) for m in memories]
        group_by_topic(memories, DefaultLifecyclePolicy())
        self.assertEqual(memories, before)

    def test_custom_policy_controls_topic(self):
        class TopicByKind:
            def should_fade(self, *a, **k): return False
            def erasure_idle_days(self): return 180
            def topic_of(self, memory): return memory.get("memory_kind")

        memories = [
            {"memory_id": "m1", "memory_kind": "episodic_candidate"},
            {"memory_id": "m2", "memory_kind": "preference_candidate"},
        ]
        groups = group_by_topic(memories, TopicByKind())
        self.assertEqual(sorted(groups), ["episodic_candidate", "preference_candidate"])


if __name__ == "__main__":
    unittest.main()


class ApplyForgettingTests(unittest.TestCase):
    def _mem(self, mid, **signals):
        record = {"memory_id": mid, "status": "accepted", "claims": []}
        record.update(signals)
        return record

    def test_memories_without_signals_stay_visible(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem("m-old"), self._mem("m-other", memory_kind="episodic_candidate")]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual([m["memory_id"] for m in visible], ["m-old", "m-other"])
        self.assertEqual(faded, [])

    def test_low_weight_and_long_idle_memory_fades(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem(
            "m-trivia", importance_weight=0.1,
            last_referenced_at="2026-01-01T00:00:00+00:00",
        )]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual(visible, [])
        self.assertEqual([m["memory_id"] for m in faded], ["m-trivia"])

    def test_recently_used_memory_stays_visible(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem(
            "m-recent", importance_weight=0.1,
            last_referenced_at="2026-12-30T00:00:00+00:00",
        )]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual(len(visible), 1)
        self.assertEqual(faded, [])

    def test_protected_memory_never_fades(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem(
            "m-chain", importance_weight=0.0,
            last_referenced_at="2026-01-01T00:00:00+00:00",
        )]
        visible, faded = apply_forgetting(
            memories, now=NOW,
            protected_memory_ids=frozenset({"m-chain"}),
        )
        self.assertEqual(len(visible), 1)
        self.assertEqual(faded, [])

    def test_malformed_signals_fail_safe_to_visible(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem("m-bad", importance_weight="not-a-number",
                              last_referenced_at="2026-01-01T00:00:00+00:00")]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual(len(visible), 1)
        self.assertEqual(faded, [])

    def test_apply_forgetting_does_not_mutate_input(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [self._mem("m", importance_weight=0.1,
                              last_referenced_at="2026-01-01T00:00:00+00:00")]
        before = [dict(m) for m in memories]
        apply_forgetting(memories, now=NOW)
        self.assertEqual(memories, before)

    def test_custom_policy_duration_controls_fade(self):
        from core.csd.lifecycle_policy import apply_forgetting, DefaultLifecyclePolicy
        memories = [self._mem("m", importance_weight=0.1,
                              last_referenced_at="2026-11-01T00:00:00+00:00")]
        _, faded_short = apply_forgetting(
            memories, now=NOW, policy=DefaultLifecyclePolicy(erasure_idle_days_value=30)
        )
        _, faded_long = apply_forgetting(
            memories, now=NOW, policy=DefaultLifecyclePolicy(erasure_idle_days_value=180)
        )
        self.assertEqual(len(faded_short), 1)
        self.assertEqual(len(faded_long), 0)


class ForgettingIntegrationTests(unittest.TestCase):
    """End-to-end: fade filter + context selector."""

    def _mem(self, mid, text, importance=0.9, last_ref="2026-12-30T00:00:00+00:00"):
        return {
            "memory_id": mid, "status": "accepted", "content": text,
            "memory_kind": "episodic_candidate",
            "claims": [{
                "claim_id": "c-" + mid, "text": text, "epistemic_type": "source_assertion",
                "uncertainty": {"label": "directly_quoted", "confidence": None},
            }],
            "created_at": "2026-11-20T08:00:00+00:00",
            "proposal_id": "p-" + mid, "decision_event_id": "d-" + mid,
            "transition_id": "t-" + mid, "policy": {"id": "test", "version": "0.1"},
            "importance_weight": importance, "last_referenced_at": last_ref,
        }

    def test_trivial_memory_does_not_enter_ordinary_context(self):
        from core.csd.lifecycle_policy import apply_forgetting
        from core.csd.prior_memory_context import build_prior_memory_context

        memories = [
            self._mem("m-important", "User prefers quiet corner seats"),
            self._mem("m-trivia", "User once wore a blue shirt", 0.05, "2026-01-01T00:00:00+00:00"),
        ]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual([m["memory_id"] for m in faded], ["m-trivia"])

        context = build_prior_memory_context(
            visible, "Where does the user like to sit?", state_version=1
        )
        ids = [m["memory_id"] for m in context["memories"]]
        self.assertIn("m-important", ids)
        self.assertNotIn("m-trivia", ids)

        # The faded memory is still retrievable by explicit historical query.
        historical = build_prior_memory_context(
            faded, "blue shirt", state_version=1
        )
        self.assertIn("m-trivia", [m["memory_id"] for m in historical["memories"]])

    def test_no_signals_means_no_fading_backward_compatible(self):
        from core.csd.lifecycle_policy import apply_forgetting
        memories = [
            {"memory_id": "m-legacy", "status": "accepted", "claims": [], "content": "x"}
        ]
        visible, faded = apply_forgetting(memories, now=NOW)
        self.assertEqual(len(visible), 1)
        self.assertEqual(faded, [])
