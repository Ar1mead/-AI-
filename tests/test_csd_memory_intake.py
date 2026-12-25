"""Tests for model-produced intake decisions (advice only)."""

from __future__ import annotations

import unittest

from core.csd.memory_intake import (
    MAX_RELATED_MEMORIES,
    MemoryIntakeDecision,
    MemoryIntakeError,
    OllamaIntakeProvider,
    intake_decision_to_salience,
    related_memory_candidates,
    validate_intake_decision,
)


class FakeProvider:
    def __init__(self, raw=None):
        self.raw = raw or '{"summary":"User likes quiet seats","action":"new","importance":0.8,"reason":"clear preference"}'
        self.calls = []

    def decide(self, conversation_text, related_memories):
        self.calls.append((conversation_text, related_memories))
        return validate_intake_decision(OllamaIntakeProvider._parse_json_object(self.raw))


class IntakeDecisionTests(unittest.TestCase):
    def test_valid_new_decision(self):
        d = validate_intake_decision({
            "summary": "User likes quiet seats", "action": "new",
            "importance": 0.8, "reason": "clear preference",
        })
        self.assertEqual(d.action, "new")
        self.assertIsNone(d.target_memory_id)
        self.assertEqual(d.payload()["importance"], 0.8)

    def test_valid_revise_decision(self):
        d = validate_intake_decision({
            "summary": "Actually prefers corner", "action": "revise",
            "importance": 0.9, "reason": "correction",
            "target_memory_id": "m1", "target_claim_id": "c1",
        })
        self.assertEqual(d.target_memory_id, "m1")
        self.assertIn("target_claim_id", d.payload())

    def test_rejects_unknown_action(self):
        with self.assertRaises(MemoryIntakeError):
            validate_intake_decision({
                "summary": "x", "action": "delete", "importance": 0.5, "reason": "y"
            })

    def test_rejects_out_of_range_importance(self):
        with self.assertRaises(MemoryIntakeError):
            validate_intake_decision({
                "summary": "x", "action": "new", "importance": 1.5, "reason": "y"
            })

    def test_rejects_extra_field(self):
        with self.assertRaises(MemoryIntakeError):
            validate_intake_decision({
                "summary": "x", "action": "new", "importance": 0.5,
                "reason": "y", "accepted": True,
            })

    def test_revise_requires_target(self):
        with self.assertRaises(MemoryIntakeError):
            validate_intake_decision({
                "summary": "x", "action": "revise", "importance": 0.5, "reason": "y"
            })

    def test_new_decision_must_not_have_target(self):
        with self.assertRaises(MemoryIntakeError):
            validate_intake_decision({
                "summary": "x", "action": "new", "importance": 0.5, "reason": "y",
                "target_memory_id": "m1", "target_claim_id": "c1",
            })

    def test_json_parse_plain_and_fenced(self):
        raw1 = '{"summary":"x","action":"new","importance":0.5,"reason":"y"}'
        raw2 = '```json\n' + raw1 + '\n```'
        self.assertEqual(
            OllamaIntakeProvider._parse_json_object(raw1),
            OllamaIntakeProvider._parse_json_object(raw2),
        )

    def test_json_parse_rejects_no_object(self):
        with self.assertRaises(MemoryIntakeError):
            OllamaIntakeProvider._parse_json_object("no json here")

    def test_salience_mapping(self):
        d = validate_intake_decision({
            "summary": "x", "action": "new", "importance": 0.7, "reason": "y"
        })
        s = intake_decision_to_salience(d)
        self.assertEqual(s["importance_weight"], 0.7)
        self.assertEqual(s["intake_action"], "new")

    def test_fake_provider_flow(self):
        p = FakeProvider()
        d = p.decide("user said they prefer quiet seats", [])
        self.assertEqual(d.summary, "User likes quiet seats")
        self.assertEqual(len(p.calls), 1)

    def test_ollama_provider_validates_config(self):
        with self.assertRaises(MemoryIntakeError):
            OllamaIntakeProvider(base_url="ftp://bad")
        with self.assertRaises(MemoryIntakeError):
            OllamaIntakeProvider(model="")


class RelatedMemoryCandidatesTests(unittest.TestCase):
    """H2 regression: real CSD memories have no top-level ``text`` field."""

    def test_grounded_memory_flattens_one_candidate_per_claim_with_real_text(self):
        candidates = related_memory_candidates([{
            "memory_id": "csd-memory:p1", "status": "accepted",
            "claims": [
                {"claim_id": "c1", "text": "User prefers window seats."},
                {"claim_id": "c2", "text": "User paid cash."},
            ],
        }])
        self.assertEqual(candidates, [
            {"memory_id": "csd-memory:p1", "claim_id": "c1", "text": "User prefers window seats."},
            {"memory_id": "csd-memory:p1", "claim_id": "c2", "text": "User paid cash."},
        ])

    def test_legacy_memory_uses_content_and_has_no_claim_target(self):
        candidates = related_memory_candidates([
            {"memory_id": "csd-memory:legacy", "status": "accepted", "content": "User likes cats."},
        ])
        self.assertEqual(candidates, [
            {"memory_id": "csd-memory:legacy", "claim_id": "", "text": "User likes cats."},
        ])

    def test_the_old_broken_reader_would_have_yielded_empty_text(self):
        # Documenting the defect: reading memory["text"] on a real record gives "".
        record = {"memory_id": "m", "claims": [{"claim_id": "c", "text": "real text"}]}
        self.assertEqual(str(record.get("text"))[:500] if record.get("text") is not None else "", "")
        self.assertEqual(related_memory_candidates([record])[0]["text"], "real text")

    def test_non_accepted_and_malformed_records_are_skipped(self):
        candidates = related_memory_candidates([
            {"memory_id": "pending", "status": "pending", "claims": [{"claim_id": "c", "text": "x"}]},
            {"claims": [{"claim_id": "c", "text": "no memory id"}]},
            {"memory_id": "ok", "status": "accepted", "claims": [{"claim_id": "c", "text": "kept"}]},
            "not a mapping",
        ])
        self.assertEqual([c["memory_id"] for c in candidates], ["ok"])

    def test_output_is_bounded(self):
        claims = [{"claim_id": f"c{i}", "text": f"t{i}"} for i in range(50)]
        candidates = related_memory_candidates([{"memory_id": "m", "status": "accepted", "claims": claims}])
        self.assertEqual(len(candidates), MAX_RELATED_MEMORIES)


if __name__ == "__main__":
    unittest.main()
