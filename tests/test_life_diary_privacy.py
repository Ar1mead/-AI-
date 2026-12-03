"""Tests for diary privacy & retention rules (Stage D)."""

from __future__ import annotations

import unittest

from core.life_engine.diary_privacy import (
    DiaryEntryMeta, DiaryPrivacyError,
    can_read, can_route_to_consumer, evaluate_retention, deletion_decision,
)


def entry(retention=30):
    return DiaryEntryMeta(
        entry_id="e1", created_at="2026-12-01T10:00:00+00:00",
        intent_source="reflection_desire", retention_days=retention,
    )


class DiaryPrivacyTests(unittest.TestCase):
    def test_private_by_default(self):
        self.assertFalse(can_read(entry(), authorization="none"))
        self.assertTrue(can_read(entry(), authorization="owner_explicit"))
        self.assertTrue(can_read(entry(), authorization="authorized_viewer"))

    def test_forbidden_consumers(self):
        for consumer in ["general_memory_retrieval", "life_snapshot", "proposal_evidence",
                         "preference_inference", "external_action"]:
            self.assertFalse(can_route_to_consumer(consumer))
        self.assertTrue(can_route_to_consumer("private_diary_reader"))

    def test_retention_not_expired(self):
        result = evaluate_retention(entry(30), now="2026-12-10T10:00:00+00:00")
        self.assertFalse(result.expired)
        self.assertFalse(result.eligible_for_erasure)

    def test_retention_expired(self):
        result = evaluate_retention(entry(30), now="2027-01-05T10:00:00+00:00")
        self.assertTrue(result.expired)
        self.assertTrue(result.eligible_for_erasure)
        self.assertFalse(result.payload()["physical_erasure_performed"])

    def test_no_retention_means_keep(self):
        result = evaluate_retention(entry(None), now="2030-01-01T10:00:00+00:00")
        self.assertFalse(result.expired)
        self.assertIn("until explicitly deleted", result.reason)

    def test_deletion_one_and_all(self):
        one = deletion_decision(["e1"], scope="one")
        self.assertEqual(one["entry_ids"], ["e1"])
        self.assertFalse(one["physical_erasure_performed"])
        all_ = deletion_decision(["e1", "e2"], scope="all")
        self.assertEqual(len(all_["entry_ids"]), 2)

    def test_bad_input(self):
        with self.assertRaises(DiaryPrivacyError):
            DiaryEntryMeta("e1", "not-a-time", "x", 30)
        with self.assertRaises(DiaryPrivacyError):
            DiaryEntryMeta("e1", "2026-12-01T10:00:00+00:00", "x", -1)
        with self.assertRaises(DiaryPrivacyError):
            deletion_decision(["e1", "e2"], scope="one")
        with self.assertRaises(DiaryPrivacyError):
            can_route_to_consumer("")

    def test_entry_payload_marks_private(self):
        p = entry().payload()
        self.assertTrue(p["is_private"])
        self.assertFalse(p["auto_converts_to_memory"])


if __name__ == "__main__":
    unittest.main()
