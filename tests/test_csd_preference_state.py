"""Tests for the preference/self-model reducer (Stage C)."""

from __future__ import annotations

import unittest

from core.csd.preference_state import (
    PreferenceRevision,
    PreferenceState,
    PreferenceStateError,
    apply_revision,
    lineage,
    propose_initial,
)


def initial(**kw):
    base = dict(
        state_id="p1", owner="user_preference", domain="dining_environment",
        statement="User prefers quiet cafes", scope="cafes", confidence=0.5,
        support_refs=["e1", "e2"], counter_refs=[], independent_source_count=2,
        reason="two independent visits", tentative=False,
    )
    base.update(kw)
    return propose_initial(**base)


class PreferenceStateTests(unittest.TestCase):
    def test_initial_state(self):
        p = initial()
        self.assertEqual(p.version, 1)
        self.assertIsNone(p.revision_of)
        self.assertEqual(p.status, "active")

    def test_single_event_tentative_capped(self):
        p = initial(support_refs=["e1"], independent_source_count=1, confidence=0.9, tentative=True)
        self.assertLessEqual(p.confidence, 0.4)

    def test_owner_domain_must_match(self):
        with self.assertRaises(PreferenceStateError):
            initial(owner="ai_interest", domain="dining_environment")
        with self.assertRaises(PreferenceStateError):
            initial(owner="user_preference", domain="research_topics")

    def test_strengthen_requires_new_independent_support(self):
        p = initial()
        with self.assertRaises(PreferenceStateError):
            apply_revision(p, PreferenceRevision("strengthen", "p1", "no new evidence"), next_state_id="p2")
        ok = apply_revision(
            p, PreferenceRevision("strengthen", "p1", "third visit",
                                  confidence_delta=0.2, new_support_refs=["e3"],
                                  independent_source_count=3),
            next_state_id="p2",
        )
        self.assertEqual(ok.version, 2)
        self.assertEqual(ok.revision_of, "p1")
        self.assertGreater(ok.confidence, p.confidence)

    def test_weaken_preserves_counter_evidence(self):
        p = initial()
        r = PreferenceRevision("weaken", "p1", "one noisy visit",
                               confidence_delta=-0.2, new_counter_refs=["c1"])
        ok = apply_revision(p, r, next_state_id="p2")
        self.assertEqual(ok.counter_refs, ("c1",))
        self.assertEqual(p.counter_refs, ())  # original unchanged

    def test_direct_correction_forces_drop(self):
        p = initial()
        r = PreferenceRevision("weaken", "p1", "user corrected",
                               confidence_delta=0.5, direct_correction=True,
                               new_counter_refs=["c1"])
        ok = apply_revision(p, r, next_state_id="p2")
        self.assertLess(ok.confidence, p.confidence)
        with self.assertRaises(PreferenceStateError):
            apply_revision(p, PreferenceRevision("strengthen", "p1", "bad",
                           confidence_delta=0.3, direct_correction=True,
                           new_support_refs=["e3"], independent_source_count=3),
                           next_state_id="p2")

    def test_narrow_and_broaden_require_scope(self):
        p = initial()
        with self.assertRaises(PreferenceStateError):
            apply_revision(p, PreferenceRevision("narrow", "p1", "missing scope"), next_state_id="p2")
        narrowed = apply_revision(p, PreferenceRevision("narrow", "p1", "only weekdays",
                                  scope="weekday cafes"), next_state_id="p2")
        self.assertEqual(narrowed.scope, "weekday cafes")

    def test_retire(self):
        p = initial()
        retired = apply_revision(p, PreferenceRevision("retire", "p1", "moved cities"), next_state_id="p2")
        self.assertEqual(retired.status, "retired")
        with self.assertRaises(PreferenceStateError):
            apply_revision(retired, PreferenceRevision("weaken", "p2", "x"), next_state_id="p3")

    def test_wrong_target_rejected(self):
        p = initial()
        with self.assertRaises(PreferenceStateError):
            apply_revision(p, PreferenceRevision("weaken", "other", "x"), next_state_id="p2")

    def test_lineage_tracks_all_versions(self):
        p1 = initial()
        p2 = apply_revision(p1, PreferenceRevision("strengthen", "p1", "more",
                            confidence_delta=0.1, new_support_refs=["e3"],
                            independent_source_count=3), next_state_id="p2")
        p3 = apply_revision(p2, PreferenceRevision("narrow", "p2", "scope",
                            scope="weekday"), next_state_id="p3")
        chain = lineage([p1, p2, p3], state_id="p3")
        self.assertEqual([s.state_id for s in chain], ["p1", "p2", "p3"])

    def test_lineage_unknown_returns_empty(self):
        self.assertEqual(lineage([initial()], state_id="unknown"), [])

    def test_payload_roundtrip_fields(self):
        data = initial().payload()
        self.assertEqual(data["owner"], "user_preference")
        self.assertIn("counter_refs", data)


if __name__ == "__main__":
    unittest.main()
