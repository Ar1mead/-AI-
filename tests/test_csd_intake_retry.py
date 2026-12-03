"""Tests for one-shot feedback retry + root-cause classification."""

from __future__ import annotations

import unittest

from core.csd.intake_retry import (
    FAILURE_CATEGORIES,
    classify_rejection,
    retry_intake_decision,
)
from core.csd.memory_intake import (
    MemoryIntakeDecision,
    MemoryIntakeError,
    validate_intake_decision,
)


GOOD = validate_intake_decision({
    "summary": "x", "action": "new", "importance": 0.5, "reason": "y"
})


class FakeProvider:
    def __init__(self, *, results=None, fail=False):
        self.results = list(results or [])
        self.fail = fail
        self.calls = []

    def decide(self, text, related, *, feedback=None):
        self.calls.append((text, related, feedback))
        if self.fail:
            raise MemoryIntakeError("model output is not valid JSON")
        return self.results.pop(0) if self.results else GOOD


class ClassificationTests(unittest.TestCase):
    def test_all_reasons_map_to_known_categories(self):
        cases = {
            "quoted text does not match source span for claim c1": "quote_mismatch",
            "referenced observation is unavailable: evt-1": "missing_observation",
            "evidence is not an observation event: evt-1": "wrong_evidence_type",
            "text locator is out of bounds for claim c1": "locator_out_of_bounds",
            "revision decision target claim is not accepted in history": "revision_target_missing",
            "revision decision claim digest mismatch": "revision_digest_mismatch",
            "inference references missing claim: c9": "inference_ref_error",
            "some totally new reason": "unknown",
        }
        for reason, expected in cases.items():
            self.assertEqual(classify_rejection(reason), expected, reason)

    def test_all_categories_are_declared(self):
        self.assertIn("quote_mismatch", FAILURE_CATEGORIES)
        self.assertIn("revision_target_missing", FAILURE_CATEGORIES)
        self.assertIn("unknown", FAILURE_CATEGORIES)


class RetryTests(unittest.TestCase):
    def test_retry_succeeds_with_feedback(self):
        provider = FakeProvider(results=[GOOD])
        outcome = retry_intake_decision(
            provider,
            conversation_text="user said X",
            related_memories=[],
            first_rejection="quoted text does not match source span for claim c1",
        )
        self.assertTrue(outcome.succeeded)
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(outcome.root_causes, ("quote_mismatch",))
        self.assertIn("quoted text does not match", provider.calls[0][2])

    def test_retry_still_fails_produces_diagnosis(self):
        provider = FakeProvider(fail=True)
        outcome = retry_intake_decision(
            provider,
            conversation_text="user said X",
            related_memories=[],
            first_rejection="revision decision target claim is not accepted in history",
        )
        self.assertFalse(outcome.succeeded)
        self.assertIsNone(outcome.decision)
        self.assertEqual(outcome.attempts, 2)
        self.assertIn("revision_target_missing", outcome.root_causes)
        self.assertIn("format_error", outcome.root_causes)
        self.assertIn("root causes", outcome.final_failure)

    def test_zero_retries_means_no_model_call(self):
        provider = FakeProvider()
        outcome = retry_intake_decision(
            provider, conversation_text="x", related_memories=[],
            first_rejection="unknown reason", max_retries=0,
        )
        self.assertFalse(outcome.succeeded)
        self.assertEqual(provider.calls, [])
        self.assertEqual(outcome.attempts, 1)

    def test_failure_categories_do_not_duplicate(self):
        provider = FakeProvider(fail=True)
        outcome = retry_intake_decision(
            provider, conversation_text="x", related_memories=[],
            first_rejection="quoted text does not match source span",
        )
        self.assertEqual(len(outcome.root_causes), len(set(outcome.root_causes)))

    def test_rejects_bad_inputs(self):
        with self.assertRaises(MemoryIntakeError):
            retry_intake_decision(
                FakeProvider(), conversation_text="x", related_memories=[],
                first_rejection="",
            )
        with self.assertRaises(MemoryIntakeError):
            retry_intake_decision(
                FakeProvider(), conversation_text="x", related_memories=[],
                first_rejection="x", max_retries=-1,
            )


if __name__ == "__main__":
    unittest.main()
