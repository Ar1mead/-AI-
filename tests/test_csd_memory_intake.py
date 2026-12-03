"""Tests for model-produced intake decisions (advice only)."""

from __future__ import annotations

import unittest

from core.csd.memory_intake import (
    MemoryIntakeDecision,
    MemoryIntakeError,
    OllamaIntakeProvider,
    intake_decision_to_salience,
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


if __name__ == "__main__":
    unittest.main()
