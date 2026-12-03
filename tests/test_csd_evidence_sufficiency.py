"""Tests for the evidence-sufficiency gate (Stage C)."""

from __future__ import annotations

import unittest

from core.csd.evidence_sufficiency import (
    CORRECTION_REVIEW,
    INSUFFICIENT,
    PROPOSE_OK,
    TENTATIVE_ONLY,
    EvidenceSufficiencyError,
    Observation,
    from_records,
    judge_sufficiency,
)


class EvidenceSufficiencyTests(unittest.TestCase):
    def test_single_ambiguous_observation_is_tentative_only(self):
        result = judge_sufficiency([Observation("e1", "evt1")])
        self.assertEqual(result.decision, TENTATIVE_ONLY)

    def test_one_direct_statement_still_tentative(self):
        result = judge_sufficiency([Observation("e1", "evt1", is_direct_statement=True, confidence=0.9)])
        self.assertEqual(result.decision, TENTATIVE_ONLY)

    def test_two_independent_encounters_with_direct_statement_ok(self):
        result = judge_sufficiency([
            Observation("e1", "evt1", is_direct_statement=True),
            Observation("e2", "evt2", is_direct_statement=True),
        ])
        self.assertEqual(result.decision, PROPOSE_OK)
        self.assertEqual(result.independent_encounters, 2)

    def test_same_encounter_multiple_events_not_independent(self):
        result = judge_sufficiency([
            Observation("e1", "evt1", is_direct_statement=True),
            Observation("e1", "evt2", is_direct_statement=True),
        ])
        self.assertEqual(result.decision, TENTATIVE_ONLY)
        self.assertEqual(result.independent_encounters, 1)

    def test_two_encounters_without_direct_statement_insufficient(self):
        result = judge_sufficiency([
            Observation("e1", "evt1"), Observation("e2", "evt2"),
        ])
        self.assertEqual(result.decision, INSUFFICIENT)

    def test_direct_correction_forces_review(self):
        result = judge_sufficiency([
            Observation("e1", "evt1", is_direct_statement=True),
            Observation("e2", "evt2", is_correction=True),
        ])
        self.assertEqual(result.decision, CORRECTION_REVIEW)
        self.assertEqual(result.evidence_ids, ("evt2",))

    def test_no_evidence_insufficient(self):
        self.assertEqual(judge_sufficiency([]).decision, INSUFFICIENT)

    def test_from_records(self):
        records = [
            {"encounter_id": "e1", "event_id": "evt1", "is_direct_statement": True},
            {"encounter_id": "e2", "event_id": "evt2", "is_direct_statement": True},
        ]
        self.assertEqual(judge_sufficiency(from_records(records)).decision, PROPOSE_OK)

    def test_bad_input_rejected(self):
        with self.assertRaises(EvidenceSufficiencyError):
            judge_sufficiency("not a list")
        with self.assertRaises(EvidenceSufficiencyError):
            judge_sufficiency([123])
        with self.assertRaises(EvidenceSufficiencyError):
            Observation("", "evt1")
        with self.assertRaises(EvidenceSufficiencyError):
            Observation("e1", "evt1", confidence=2.0)


if __name__ == "__main__":
    unittest.main()
