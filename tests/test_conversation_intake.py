"""End-to-end orchestration tests for the conversation-end wire."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd import CognitiveMemoryStore, MemoryIntakeDecision
from qqbot_host.conversation_intake import (
    IntakeFlowError,
    process_conversation_end,
)
from qqbot_host.review_queue import ReviewQueue


class FakeProvider:
    def __init__(self, decision, fail_times=0):
        self.decision = decision
        self.fail_times = fail_times
        self.calls = 0

    def decide(self, text, related, **kw):
        self.calls += 1
        if self.calls <= self.fail_times:
            from core.csd import MemoryIntakeError
            raise MemoryIntakeError("simulated bad output")
        if isinstance(self.decision, MemoryIntakeDecision):
            return self.decision
        return MemoryIntakeDecision(**self.decision)


def new_decision(**kw):
    base = dict(summary="User likes quiet seats", action="new",
                importance=0.7, reason="clear preference")
    base.update(kw)
    return MemoryIntakeDecision(**base)


class ConversationIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "intake.sqlite3")
        self.queue = ReviewQueue(Path(self.temp.name) / "review.json")
        self.sidecar = Path(self.temp.name) / "layers.json"

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _run(self, provider, text="User said they prefer quiet corner seats"):
        return process_conversation_end(
            self.store,
            conversation_text=text,
            source_ref="fixture://conversation",
            provider=provider,
            review_queue=self.queue,
            sidecar_path=self.sidecar,
        )

    def test_new_memory_stored_with_summary_layer(self):
        result = self._run(FakeProvider(new_decision()))
        self.assertEqual(result.status, "stored")
        self.assertIsNotNone(result.memory_id)
        self.assertEqual(result.summary, "User likes quiet seats")
        self.assertEqual(len(self.store.get_memories()), 1)
        self.assertIn(result.memory_id, self.sidecar.read_text(encoding="utf-8"))
        self.assertEqual(self.queue.counts()["total"], 0)

    def test_summary_is_not_the_claim_text(self):
        self._run(FakeProvider(new_decision()))
        memory = self.store.get_memories()[0]
        # CSD stores the VERBATIM text, not the model's paraphrase
        self.assertEqual(memory["claims"][0]["text"], "User said they prefer quiet corner seats")

    def test_revision_target_is_stored_as_new(self):
        # first memory
        first = self._run(FakeProvider(new_decision(summary="first")))
        decision = new_decision(
            action="revise", summary="second", reason="correction",
            target_memory_id=first.memory_id, target_claim_id="no-such-claim",
        )
        result = self._run(FakeProvider(decision), text="User now prefers window seats")
        self.assertEqual(result.status, "stored")  # bad target -> new
        self.assertEqual(len(self.store.get_memories()), 2)

    def test_model_format_failure_is_queued(self):
        result = self._run(FakeProvider(new_decision(), fail_times=99))
        self.assertEqual(result.status, "review_queued")
        self.assertEqual(self.queue.counts()["pending"], 1)
        # observation still persisted (by event id), no memory accepted
        self.assertEqual(len(self.store.get_memories()), 0)
        obs_events = self.store._db.execute(
            "SELECT event_id FROM events WHERE event_type='experience.observation_recorded.v1'"
        ).fetchall()
        self.assertGreater(len(obs_events), 0)

    def test_empty_text_rejected(self):
        with self.assertRaises(IntakeFlowError):
            self._run(FakeProvider(new_decision()), text="")

    def test_two_conversations_produce_two_memories(self):
        self._run(FakeProvider(new_decision(), ), text="User likes cats")
        self._run(FakeProvider(new_decision(), ), text="User likes dogs")
        self.assertEqual(len(self.store.get_memories()), 2)


if __name__ == "__main__":
    unittest.main()
