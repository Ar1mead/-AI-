"""End-to-end orchestration tests for the conversation-end wire."""

from __future__ import annotations

from pathlib import Path
import json
import logging
import tempfile
import unittest

from core.csd import (
    CognitiveEvent,
    CognitiveIntegrityError,
    CognitiveMemoryStore,
    MemoryIntakeDecision,
    MemoryIntakeError,
    PriorMemoryContextError,
)
from core.csd.cognitive import GROUNDED_PROPOSAL_EVENT, OBSERVATION_EVENT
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

    def test_model_receives_real_prior_memory_content_as_revision_candidates(self):
        """H1/H2 regression.

        Before the fix, the production path passed ``related_memories=[]`` and the
        provider read a non-existent ``memory["text"]`` field, so the model never
        saw prior memory content and could only hallucinate revision targets.
        The provider must now receive the real claim text and claim_id of an
        existing accepted memory.
        """
        first_text = "User said they prefer quiet corner seats"
        self._run(FakeProvider(new_decision()), text=first_text)
        first_memory = self.store.get_memories()[0]
        real_claim_id = first_memory["claims"][0]["claim_id"]

        class RecordingProvider(FakeProvider):
            def __init__(self):
                super().__init__(new_decision())
                self.seen_related = None

            def decide(self, text, related, **kw):
                self.seen_related = list(related)
                return super().decide(text, related, **kw)

        provider = RecordingProvider()
        self._run(provider, text="Actually the user now prefers window seats")
        self.assertIsNotNone(provider.seen_related)
        self.assertEqual(len(provider.seen_related), 1)
        candidate = provider.seen_related[0]
        self.assertEqual(candidate["memory_id"], first_memory["memory_id"])
        self.assertEqual(candidate["claim_id"], real_claim_id)
        self.assertEqual(candidate["text"], first_text)

    def test_model_can_target_a_real_claim_and_revision_is_stored(self):
        """With real candidates visible, a correct revise decision is stored as a
        revision (not silently degraded to a new memory)."""
        first_text = "User said they prefer quiet corner seats"
        self._run(FakeProvider(new_decision()), text=first_text)
        first_memory = self.store.get_memories()[0]

        decision = new_decision(
            action="revise", summary="corrected", reason="correction",
            target_memory_id=first_memory["memory_id"],
            target_claim_id=first_memory["claims"][0]["claim_id"],
        )
        result = self._run(FakeProvider(decision), text="Actually the user now prefers window seats")
        self.assertEqual(result.status, "revision_stored")
        memories = self.store.get_memories()
        self.assertEqual(len(memories), 2)
        self.assertEqual(memories[1]["operation"], "revise")
        self.assertEqual(memories[1]["revises"]["claim_id"], first_memory["claims"][0]["claim_id"])


class _StaleThenProvider:
    """Provider that makes the FIRST proposal stale so CSD defers it, then on
    retry returns ``retry_decision``.

    It advances the store's authoritative state_version during the first
    decide() call (by accepting a real, unrelated memory through the normal
    CSD path). The intake flow read state_version *before* calling decide(),
    so its first proposal is now stale and CSD defers it -> retry path runs.
    The retry then re-reads state_version and builds a fresh proposal. This
    exercises the real CSD rejection/retry path without mocking the store.
    """

    def __init__(self, store, retry_decision, first_decision=None):
        self.store = store
        self.retry_decision = retry_decision
        self.first_decision = first_decision or new_decision(summary="stale first")
        self.calls = 0
        self.seen_related = []

    def decide(self, text, related, **kw):
        self.calls += 1
        self.seen_related.append(list(related))
        if self.calls == 1:
            # Advance state_version through a real accepted memory.
            obs_id = f"evt-advance-{id(self)}"
            self.store.submit_event(CognitiveEvent(
                event_id=obs_id, occurred_at="2026-11-20T08:00:00+00:00",
                correlation_id=f"c-{obs_id}", event_type=OBSERVATION_EVENT, source="test.retry",
                payload={"observation_id": f"obs-{obs_id}", "observation_kind": "text_fixture",
                         "content": "Unrelated filler to advance state.",
                         "source_ref": "fixture://advance", "observed_at": "2026-11-20T07:59:00+00:00",
                         "coverage": {"modality": "text", "complete_for_fixture": True}},
            ))
            ver = self.store.get_state_snapshot()["state_version"]
            self.store.submit_event(CognitiveEvent(
                event_id=f"prop-advance-{id(self)}", occurred_at="2026-11-20T09:00:00+00:00",
                correlation_id=f"p-{obs_id}", event_type=GROUNDED_PROPOSAL_EVENT, source="test.retry",
                payload={"proposal_id": f"padv-{id(self)}", "memory_kind": "episodic_candidate",
                         "claims": [{"claim_id": f"cadv-{id(self)}", "text": "Unrelated filler to advance state.",
                                     "epistemic_type": "source_assertion",
                                     "evidence": [{"event_id": obs_id,
                                                   "locator": {"kind": "text_range", "unit": "unicode_codepoint", "start": 0, "end": 34},
                                                   "quoted_text": "Unrelated filler to advance state."}],
                                     "uncertainty": {"label": "directly_quoted", "confidence": None}}],
                         "origin": {"component": "test.retry", "version": "0.1"},
                         "based_on": {"state_version": ver}, "operation": "create"},
            ))
            assert self.store.evaluate_proposal(f"padv-{id(self)}")["status"] == "accepted"
            return self.first_decision
        return self.retry_decision


class RetryPathTests(unittest.TestCase):
    """D4: the retry path must bind a revised target exactly like the first attempt."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "retry.sqlite3")
        self.queue = ReviewQueue(Path(self.temp.name) / "review.json")
        self.sidecar = Path(self.temp.name) / "layers.json"

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _run(self, provider, text):
        return process_conversation_end(
            self.store, conversation_text=text, source_ref="fixture://retry",
            provider=provider, review_queue=self.queue, sidecar_path=self.sidecar,
        )

    def _store_original(self, text="User said they prefer quiet corner seats"):
        self._run(FakeProvider(new_decision()), text)
        return self.store.get_memories()[0]

    def _assert_retry_happened(self, provider):
        self.assertEqual(provider.calls, 2, "test must exercise the retry path")

    def test_retry_with_valid_revise_decision_is_stored_as_revision(self):
        original = self._store_original()
        provider = _StaleThenProvider(self.store, new_decision(
            action="revise", summary="corrected on retry", reason="correction",
            target_memory_id=original["memory_id"],
            target_claim_id=original["claims"][0]["claim_id"],
        ))
        result = self._run(provider, "Actually the user now prefers window seats")
        self._assert_retry_happened(provider)
        self.assertEqual(result.status, "revision_stored")
        self.assertEqual(result.attempts, 2)
        revised = [m for m in self.store.get_memories() if m.get("operation") == "revise"]
        self.assertEqual(len(revised), 1)
        self.assertEqual(revised[0]["revises"]["memory_id"], original["memory_id"])
        self.assertEqual(revised[0]["revises"]["claim_id"], original["claims"][0]["claim_id"])
        # The retry call received the real candidate for the original claim.
        self.assertIn(
            {"memory_id": original["memory_id"], "claim_id": original["claims"][0]["claim_id"],
             "text": "User said they prefer quiet corner seats"},
            provider.seen_related[1],
        )

    def test_retry_revise_with_unknown_memory_is_stored_as_new(self):
        self._store_original()
        provider = _StaleThenProvider(self.store, new_decision(
            action="revise", summary="x", reason="correction",
            target_memory_id="csd-memory:does-not-exist", target_claim_id="c",
        ))
        result = self._run(provider, "Unrelated new content entirely")
        self._assert_retry_happened(provider)
        # Owner contract: unbindable target -> stored as a NEW memory, not a revision.
        self.assertEqual(result.status, "stored")
        operations = [m.get("operation") for m in self.store.get_memories()]
        self.assertEqual(len(operations), 3)   # original + state-advance filler + this one
        self.assertNotIn("revise", operations)

    def test_retry_revise_with_claim_not_in_target_memory_is_stored_as_new(self):
        original = self._store_original()
        # A different accepted memory that owns a real claim.
        self._run(FakeProvider(new_decision(summary="other")), text="The user paid cash today")
        other = [m for m in self.store.get_memories() if m["proposal_id"] != original["proposal_id"]][0]
        provider = _StaleThenProvider(self.store, new_decision(
            action="revise", summary="x", reason="correction",
            target_memory_id=original["memory_id"],          # correct memory
            target_claim_id=other["claims"][0]["claim_id"],   # claim belongs to ANOTHER memory
        ))
        result = self._run(provider, "Some unrelated later remark")
        self._assert_retry_happened(provider)
        self.assertEqual(result.status, "stored")
        self.assertNotIn("revise", [m.get("operation") for m in self.store.get_memories()])

    def test_retry_with_new_decision_is_stored_as_new(self):
        self._store_original()
        provider = _StaleThenProvider(self.store, new_decision(summary="fresh on retry"))
        result = self._run(provider, "A brand new preference for tea")
        self._assert_retry_happened(provider)
        self.assertEqual(result.status, "stored")
        self.assertEqual(result.summary, "fresh on retry")

    def test_retry_failure_keeps_prior_behaviour_and_queues_review(self):
        """When the retry also fails, the existing contract holds: nothing is
        accepted, the item is queued, and the verbatim observation persists."""
        self._store_original()
        before = len(self.store.get_memories())
        # First call stale -> deferred; retry raises MemoryIntakeError -> retry fails.
        class Flaky(_StaleThenProvider):
            def decide(self, text, related, **kw):
                out = super().decide(text, related, **kw)
                if self.calls == 2:
                    raise MemoryIntakeError("retry model output invalid")
                return out
        provider = Flaky(self.store, new_decision(summary="never used"))
        result = self._run(provider, "Content whose retry will fail")
        self._assert_retry_happened(provider)
        self.assertEqual(result.status, "review_queued")
        self.assertEqual(len(self.store.get_memories()), before + 1)  # only the state-advance filler
        self.assertEqual(self.queue.counts()["pending"], 1)
        obs = self.store._db.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='experience.observation_recorded.v1'"
        ).fetchone()[0]
        self.assertGreaterEqual(obs, 1)


class RetrievalFailureTests(unittest.TestCase):
    """D5: retrieval errors must be recorded, never silently treated as 'no memories'."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "rf.sqlite3")
        self.queue = ReviewQueue(Path(self.temp.name) / "review.json")
        self.sidecar = Path(self.temp.name) / "layers.json"
        self.secret_text = "SECRET-CONVERSATION-BODY-must-not-be-logged"

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _run(self, provider, text):
        return process_conversation_end(
            self.store, conversation_text=text, source_ref="fixture://rf",
            provider=provider, review_queue=self.queue, sidecar_path=self.sidecar,
        )

    def _capture_log(self):
        import logging
        logger = logging.getLogger("qqbot_host.conversation_intake")
        records = []

        class Handler(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = Handler(level=logging.DEBUG)
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.removeHandler, handler)
        return records

    def test_expected_prior_memory_context_error_is_logged_and_degrades(self):
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        records = self._capture_log()
        with mock.patch.object(
            mod, "build_prior_memory_context",
            side_effect=PriorMemoryContextError("duplicate memory_id has conflicting content"),
        ):
            provider = FakeProvider(new_decision())
            result = self._run(provider, self.secret_text)
        self.assertEqual(result.status, "stored")          # safe degrade: intake continues
        self.assertEqual(provider.calls, 1)               # model still consulted
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].levelno, logging.WARNING)
        self.assertIn("PriorMemoryContextError", records[0].getMessage())
        self.assertIn("conflicting content", records[0].getMessage())
        self.assertNotIn(self.secret_text, records[0].getMessage())

    def test_unexpected_error_is_logged_with_traceback_and_degrades(self):
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        records = self._capture_log()
        boom = TypeError("simulated programmer bug")
        with mock.patch.object(mod, "build_prior_memory_context", side_effect=boom):
            result = self._run(FakeProvider(new_decision()), self.secret_text)
        self.assertEqual(result.status, "stored")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].levelno, logging.ERROR)
        self.assertIn("TypeError", records[0].getMessage())
        self.assertIsNotNone(records[0].exc_info, "unexpected errors must carry a traceback")
        self.assertNotIn(self.secret_text, records[0].getMessage())

    def test_retrieval_failure_is_not_confused_with_real_candidates(self):
        """With retrieval broken, the model must receive an EMPTY list (no
        candidates), not stale or fabricated ones -- and must still be called."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        with mock.patch.object(mod, "build_prior_memory_context", side_effect=RuntimeError("db down")):
            provider = RecordingProvider()
            self._run(provider, "User now prefers window seats")
        self.assertEqual(provider.seen_related, [])
        self.assertEqual(provider.calls, 1)

    def test_retrieval_success_does_not_log(self):
        records = self._capture_log()
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        self.assertEqual([r for r in records if r.levelno >= logging.WARNING], [])


class CognitiveIntegrityFailClosedTests(unittest.TestCase):
    """CognitiveIntegrityError must never be degraded into normal intake.

    An inconsistent CSD projection/history is not "no candidates" and not "a bad
    revision target". In every path the flow must stop without writing a new
    memory, a revision link, or a sidecar entry.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "integrity.sqlite3")
        self.queue = ReviewQueue(Path(self.temp.name) / "review.json")
        self.sidecar = Path(self.temp.name) / "layers.json"

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def _run(self, provider, text="User said they prefer quiet corner seats"):
        return process_conversation_end(
            self.store, conversation_text=text, source_ref="fixture://integrity",
            provider=provider, review_queue=self.queue, sidecar_path=self.sidecar,
        )

    def _counts(self):
        memories = len(self.store.get_memories())
        obs = self.store._db.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='experience.observation_recorded.v1'"
        ).fetchone()[0]
        sidecar = self.sidecar.read_text(encoding="utf-8") if self.sidecar.exists() else ""
        return memories, obs, sidecar

    def _full_state(self):
        """Everything that constitutes cognitive state: memories, every event,
        and the sidecar. Used to prove a failed intake changed nothing."""
        total_events = self.store._db.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
        memories = self.store.get_memories()
        sidecar = self.sidecar.read_text(encoding="utf-8") if self.sidecar.exists() else ""
        return {
            "total_events": total_events,
            "memory_ids": [m["memory_id"] for m in memories],
            "memory_json": [json.dumps(m, sort_keys=True) for m in memories],
            "sidecar": sidecar,
            "state_version": self.store.get_state_snapshot()["state_version"],
        }

    def _assert_state_unchanged(self, before):
        after = self._full_state()
        self.assertEqual(after["total_events"], before["total_events"],
                         "cognitive events were appended despite the abort")
        self.assertEqual(after["memory_ids"], before["memory_ids"],
                         "memories changed despite the abort")
        self.assertEqual(after["memory_json"], before["memory_json"],
                         "memory content changed despite the abort")
        self.assertEqual(after["sidecar"], before["sidecar"],
                         "sidecar changed despite the abort")
        self.assertEqual(after["state_version"], before["state_version"],
                         "authoritative state version advanced despite the abort")

    def _assert_no_cognitive_write(self, memories_before, obs_events_before, sidecar_before=""):
        """No new accepted memory and no new sidecar entry; the immutable
        observation may remain."""
        self.assertEqual(len(self.store.get_memories()), memories_before,
                         "a memory was written despite a cognitive integrity error")
        obs_events = self.store._db.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='experience.observation_recorded.v1'"
        ).fetchone()[0]
        self.assertGreaterEqual(obs_events, obs_events_before)
        sidecar_after = self.sidecar.read_text(encoding="utf-8") if self.sidecar.exists() else ""
        self.assertEqual(sidecar_after, sidecar_before,
                         "a summary sidecar entry was written despite the abort")

    # --- pre-flight: nothing at all is written --------------------------

    def test_integrity_error_detected_before_any_write_leaves_state_untouched(self):
        """Corruption visible at the pre-flight read must abort BEFORE the
        observation event is appended: zero events, zero memories, unchanged
        state version."""
        from unittest import mock
        before = self._full_state()
        provider = FakeProvider(new_decision())
        with mock.patch.object(
            CognitiveMemoryStore, "get_state_snapshot",
            side_effect=CognitiveIntegrityError("decision history is inconsistent"),
        ):
            result = self._run(provider)
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertIn("cognitive_state_corrupted", result.reason)
        self.assertEqual(provider.calls, 0, "the model must not be consulted")
        self._assert_state_unchanged(before)

    def test_second_call_after_integrity_failure_still_sees_pristine_state(self):
        """A failed intake must not leave residue that changes the next run."""
        from unittest import mock
        with mock.patch.object(
            CognitiveMemoryStore, "get_state_snapshot",
            side_effect=CognitiveIntegrityError("boom"),
        ):
            first = self._run(FakeProvider(new_decision()))
        self.assertEqual(first.status, "failed")
        baseline = self._full_state()
        # Store is healthy again: a normal intake must behave exactly as if the
        # failed run never happened (no half-written observation to trip over).
        second = self._run(FakeProvider(new_decision()))
        self.assertEqual(second.status, "stored")
        self.assertEqual(len(self.store.get_memories()), 1)
        self.assertEqual(self._full_state()["total_events"], baseline["total_events"] + 3)

    # --- retrieval path -------------------------------------------------

    def test_retrieval_integrity_error_fails_closed_without_writing(self):
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        before = self._counts()
        provider = FakeProvider(new_decision())
        with mock.patch.object(
            mod, "build_prior_memory_context",
            side_effect=CognitiveIntegrityError("accepted_memories projection is inconsistent"),
        ):
            result = self._run(provider)
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertIn("cognitive_state_corrupted", result.reason)
        # The model must NOT be consulted: no point advising on a broken store.
        self.assertEqual(provider.calls, 0)
        self._assert_no_cognitive_write(*before)

    # --- first-attempt revision path ------------------------------------

    def test_revision_resolver_integrity_error_fails_closed_not_as_new_memory(self):
        """A corrupted store while binding a revision target must not be
        disguised as "the model picked a bad id" and stored as a new memory."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        target = self.store.get_memories()[0]
        before = self._counts()
        provider = FakeProvider(new_decision(
            action="revise", summary="correction", reason="correction",
            target_memory_id=target["memory_id"],
            target_claim_id=target["claims"][0]["claim_id"],
        ))
        with mock.patch.object(
            mod, "resolve_accepted_claim_reference",
            side_effect=CognitiveIntegrityError("accepted memory lineage is inconsistent"),
        ):
            result = self._run(provider, "Actually the user now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self._assert_no_cognitive_write(*before)

    # --- retry path -----------------------------------------------------

    def test_retry_revision_resolver_integrity_error_fails_closed(self):
        """Same guarantee on the retry path."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        target = self.store.get_memories()[0]
        before = self._counts()

        real_resolver = mod.resolve_accepted_claim_reference
        calls = {"n": 0}

        def flaky_resolver(*args, **kwargs):
            calls["n"] += 1
            # The FIRST attempt uses an action="new" decision and never reaches
            # the resolver, so the resolver's first call IS the retry.
            raise CognitiveIntegrityError("decision history is inconsistent")

        retry_decision = new_decision(
            action="revise", summary="correction", reason="correction",
            target_memory_id=target["memory_id"],
            target_claim_id=target["claims"][0]["claim_id"],
        )
        provider = _StaleThenProvider(self.store, retry_decision)

        with mock.patch.object(mod, "resolve_accepted_claim_reference", side_effect=flaky_resolver):
            result = self._run(provider, "Actually the user now prefers window seats")

        self.assertEqual(provider.calls, 2, "test must exercise the retry path")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        # _StaleThenProvider accepts one filler memory to advance state_version;
        # that is fixture bookkeeping, not intake output. Assert that THIS
        # conversation produced no accepted memory.
        stored_texts = [
            claim.get("text", "")
            for memory in self.store.get_memories()
            for claim in memory.get("claims", [])
        ]
        self.assertNotIn("Actually the user now prefers window seats", stored_texts)
        sidecar_after = self.sidecar.read_text(encoding="utf-8") if self.sidecar.exists() else ""
        self.assertNotIn("Actually the user now prefers window seats", sidecar_after)

    # --- CSD write path -------------------------------------------------

    def test_integrity_error_while_evaluating_proposal_fails_closed(self):
        """CSD may itself raise during evaluate_proposal. That must also abort,
        not escape as an unhandled exception or write partial state."""
        from unittest import mock
        before = self._counts()
        provider = FakeProvider(new_decision())
        with mock.patch.object(
            CognitiveMemoryStore, "evaluate_proposal",
            side_effect=CognitiveIntegrityError("decision replay failed"),
        ):
            result = self._run(provider)
        self.assertEqual(result.status, "failed")
        self._assert_no_cognitive_write(*before)

    # --- projection integrity: pre-flight must catch corruption too ------

    def test_corrupted_projection_is_caught_before_any_event_is_written(self):
        """A corrupted accepted-memory projection must abort BEFORE the
        observation event is appended.

        get_state_snapshot() swallows the projection assertion and only reports
        projection_consistent=False, so the pre-flight must check that flag.
        Before the fix, the corruption was only detected later by
        store.get_memories() during retrieval -- after the observation event
        had already been written. This test proves the event log is untouched.
        """
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        row = self.store._db.execute(
            "SELECT memory_id, memory_json FROM accepted_memories LIMIT 1"
        ).fetchone()
        bad = json.loads(row["memory_json"])
        bad["claims"][0]["text"] = "TAMPERED"
        self.store._db.execute(
            "UPDATE accepted_memories SET memory_json=? WHERE memory_id=?",
            (json.dumps(bad), row["memory_id"]),
        )
        # Note: get_state_snapshot() still works and reports projection_consistent=False;
        # reading events directly is the only way to inspect state without tripping the assertion.
        events_before = self.store._db.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
        obs_before = self.store._db.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='experience.observation_recorded.v1'"
        ).fetchone()[0]
        provider = FakeProvider(new_decision())
        result = self._run(provider, "User now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertEqual(provider.calls, 0, "the model must not be consulted on a corrupt store")
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                         events_before)
        self.assertEqual(
            self.store._db.execute(
                "SELECT COUNT(*) FROM events WHERE event_type='experience.observation_recorded.v1'"
            ).fetchone()[0],
            obs_before,
            "the observation event must not be written when the projection is corrupt",
        )

    # --- projection integrity: preference and goal-terminal families -----

    def _seed_preference(self):
        """Accept one real preference through CSD so its projection has a row."""
        from tests.test_csd_preference_revision import interaction, proposal
        for i in range(2):
            self.store.submit_event(interaction(f"penc-{i}", at=f"2026-12-03T1{i}:00:00+00:00"))
        self.store.submit_event(proposal(
            "pref-intake-1", "pref-state-1", ["evt-penc-0", "evt-penc-1"], based_on=0,
        ))
        result = self.store.evaluate_preference_proposal("pref-intake-1")
        self.assertEqual(result["status"], "accepted", result)

    def test_corrupted_preference_projection_fails_closed_without_writing(self):
        """A corrupted preference projection must abort intake BEFORE any write.

        get_state_snapshot() previously checked only accepted-memory, motivation
        and goal projections, so projection_consistent was True while the
        preference family was inconsistent. Intake would proceed and append
        events to a store that is not fully consistent.
        """
        self._seed_preference()
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id, state_version FROM preference_versions LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE preference_versions SET state_json='{}' WHERE state_id=? AND state_version=?",
            (row["state_id"], row["state_version"]),
        )
        # The snapshot must now report the preference family as inconsistent.
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"])
        self.assertFalse(snap["projection_consistent"])

        events_before = self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        provider = FakeProvider(new_decision())
        result = self._run(provider, "User now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertEqual(provider.calls, 0, "the model must not be consulted")
        self.assertEqual(
            self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            events_before,
            "no cognitive event may be written when the preference projection is inconsistent",
        )

    def _seed_goal_terminal(self):
        """Accept one real goal terminal outcome through CSD."""
        from tests.test_csd_goal_terminal_revision import resolution_evidence, terminal_proposal
        from tests.test_csd_goals import add_internal_signal, goal_event
        signal_id = add_internal_signal(self.store, suffix="intake-gt")
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(goal_event("intake-gt-batch", [signal_id], state_version=version))
        self.store.evaluate_goal_batch_proposal("intake-gt-batch")
        goal = self.store.get_goals()[0]
        self.store.submit_event(resolution_evidence("evt-intake-res-1"))
        version = self.store.get_state_snapshot()["state_version"]
        self.store.submit_event(terminal_proposal(
            "intake-gt-p1", goal["goal_id"], goal["goal_version"],
            ["evt-intake-res-1"], "satisfied", version,
        ))
        result = self.store.evaluate_goal_terminal_proposal("intake-gt-p1")
        self.assertEqual(result["status"], "accepted", result)

    def test_corrupted_goal_terminal_projection_fails_closed_without_writing(self):
        """A corrupted goal-terminal projection must abort intake BEFORE any write."""
        self._seed_goal_terminal()
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_version FROM goal_terminal_outcomes LIMIT 1"
        ).fetchone()
        self.store._db.execute(
            "UPDATE goal_terminal_outcomes SET outcome_json='{}' WHERE outcome_id=? AND outcome_version=?",
            (row["outcome_id"], row["outcome_version"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"])
        self.assertFalse(snap["projection_consistent"])

        events_before = self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        provider = FakeProvider(new_decision())
        result = self._run(provider, "User now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertEqual(provider.calls, 0, "the model must not be consulted")
        self.assertEqual(
            self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            events_before,
            "no cognitive event may be written when the goal-terminal projection is inconsistent",
        )

    def test_corrupted_preference_current_table_fails_closed_without_writing(self):
        """A tampered `preferences` current-state table must abort intake before
        any write. The version table stays intact, so this exercises the new
        current-table reconciliation, not the old versions check."""
        self._seed_preference()
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])
        row = self.store._db.execute(
            "SELECT state_id, state_json FROM preferences LIMIT 1"
        ).fetchone()
        bad = json.loads(row["state_json"])
        bad["statement"] = "User prefers loud middle seats"
        self.store._db.execute(
            "UPDATE preferences SET state_json=? WHERE state_id=?",
            (json.dumps(bad), row["state_id"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["preference_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

        events_before = self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        provider = FakeProvider(new_decision())
        result = self._run(provider, "User now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertEqual(provider.calls, 0, "the model must not be consulted")
        self.assertEqual(
            self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            events_before,
            "no cognitive event may be written when the preference current table is inconsistent",
        )

    def test_corrupted_goal_terminal_current_table_fails_closed_without_writing(self):
        """A tampered `goal_terminal_current` table must abort intake before any
        write. `goal_terminal_outcomes` stays intact."""
        self._seed_goal_terminal()
        self.assertTrue(self.store.get_state_snapshot()["projection_consistent"])
        row = self.store._db.execute(
            "SELECT outcome_id, outcome_json FROM goal_terminal_current LIMIT 1"
        ).fetchone()
        bad = json.loads(row["outcome_json"])
        bad["status"] = "abandoned"
        self.store._db.execute(
            "UPDATE goal_terminal_current SET outcome_json=? WHERE outcome_id=?",
            (json.dumps(bad), row["outcome_id"]),
        )
        snap = self.store.get_state_snapshot()
        self.assertFalse(snap["goal_terminal_projection_consistent"], snap)
        self.assertFalse(snap["projection_consistent"])

        events_before = self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        provider = FakeProvider(new_decision())
        result = self._run(provider, "User now prefers window seats")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        self.assertEqual(provider.calls, 0, "the model must not be consulted")
        self.assertEqual(
            self.store._db.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            events_before,
            "no cognitive event may be written when the goal-terminal current table is inconsistent",
        )

    def test_retry_path_also_checks_projection_consistency(self):
        """The retry path re-reads state_version; it must use the same
        consistency-checked helper as the pre-flight, not a bare snapshot."""
        self._run(FakeProvider(new_decision()), "User said they prefer quiet corner seats")
        target = self.store.get_memories()[0]
        provider = _StaleThenProvider(self.store, new_decision(
            action="new", summary="retry",
        ))
        # Corrupt the projection during the SECOND decide() -- i.e. the retry
        # call -- so the retry's state_version read is the first to see it.
        # (Corrupting on the first call would trip evaluate_proposal's own
        # projection assertion before the retry path is reached.)
        real_decide = provider.decide

        def corrupting_decide(text, related, **kw):
            out = real_decide(text, related, **kw)
            if provider.calls == 2:
                row = self.store._db.execute(
                    "SELECT memory_id, memory_json FROM accepted_memories LIMIT 1"
                ).fetchone()
                bad = json.loads(row["memory_json"])
                bad["claims"][0]["text"] = "TAMPERED"
                self.store._db.execute(
                    "UPDATE accepted_memories SET memory_json=? WHERE memory_id=?",
                    (json.dumps(bad), row["memory_id"]),
                )
            return out

        provider.decide = corrupting_decide
        result = self._run(provider, "Actually the user now prefers window seats")
        self.assertEqual(provider.calls, 2, "test must exercise the retry path")
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.memory_id)
        # No memory was accepted for THIS conversation (read raw rows, because
        # get_memories() itself would trip the corrupted projection assertion).
        rows = self.store._db.execute("SELECT memory_json FROM accepted_memories").fetchall()
        all_texts = []
        for r in rows:
            m = json.loads(r["memory_json"])
            all_texts.extend(c.get("text", "") for c in m.get("claims", []))
        self.assertNotIn("Actually the user now prefers window seats", all_texts)

    # --- success path: memory_id must not depend on a projection read ----

    def test_success_path_reads_memory_id_from_the_decision_event(self):
        """A fresh accept returns no "decision" key, so the flow must read the
        immutable decision event by id rather than fall back to get_memories().
        That fallback could raise on a corrupt projection AFTER the memory was
        accepted, producing a "failed, nothing written" result for a memory
        that was in fact written."""
        provider = FakeProvider(new_decision(
            summary="User likes tea", action="new", reason="clear preference",
        ))
        result = self._run(provider, "User said they like tea.")
        self.assertEqual(result.status, "stored")
        # The returned memory_id must match the accepted memory exactly.
        self.assertEqual(result.memory_id, self.store.get_memories()[0]["memory_id"])
        decision_row = self.store._db.execute(
            "SELECT payload_ref FROM events WHERE event_type='cognition.memory_candidate_decided.v1' "
            "ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(decision_row)
        payload = json.loads(self.store._db.execute(
            "SELECT payload_json FROM payloads WHERE payload_ref=?", (decision_row["payload_ref"],)
        ).fetchone()["payload_json"])
        self.assertEqual(payload["outcome"], "accepted")
        self.assertEqual(payload["memory_id"], result.memory_id)

    def test_memory_id_is_resolved_without_a_projection_read(self):
        """Prove the success path does not depend on get_memories() for memory_id.

        get_memories() asserts projection consistency. If the flow still fell
        back to it, an accepted memory would be reported as "failed" whenever
        the projection check trips after acceptance. We simulate exactly that:
        the memory is accepted, then get_memories() raises.
        """
        from unittest import mock
        real_get_memories = self.store.get_memories
        calls = {"n": 0}

        def flaky_get_memories(*a, **k):
            calls["n"] += 1
            # Allow the retrieval call (step 2), fail the success-path fallback.
            if calls["n"] >= 2:
                raise CognitiveIntegrityError("projection broke after acceptance")
            return real_get_memories(*a, **k)

        with mock.patch.object(CognitiveMemoryStore, "get_memories", side_effect=flaky_get_memories):
            result = self._run(FakeProvider(new_decision(
                summary="User likes tea", action="new", reason="clear preference",
            )), "User said they like tea.")
        # The memory WAS accepted; the flow must report it, not "failed".
        self.assertEqual(result.status, "stored")
        self.assertIsNotNone(result.memory_id)
        self.assertTrue(result.memory_id.startswith("csd-memory:"))
        self.assertEqual(len(self.store.get_memories()), 1)

    # --- contrast: ordinary failures still degrade ----------------------

    def test_ordinary_retrieval_error_still_degrades_and_stores(self):
        """Guard against over-correction: non-integrity failures must keep
        degrading, otherwise this fix would break normal intake."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        before = self._counts()
        with mock.patch.object(mod, "build_prior_memory_context", side_effect=RuntimeError("db down")):
            result = self._run(FakeProvider(new_decision()))
        self.assertEqual(result.status, "stored")
        self.assertEqual(len(self.store.get_memories()), before[0] + 1)

    def test_prior_memory_context_error_still_degrades_and_stores(self):
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        before = self._counts()
        with mock.patch.object(
            mod, "build_prior_memory_context",
            side_effect=PriorMemoryContextError("duplicate memory_id has conflicting content"),
        ):
            result = self._run(FakeProvider(new_decision()))
        self.assertEqual(result.status, "stored")
        self.assertEqual(len(self.store.get_memories()), before[0] + 1)

    def test_load_related_candidates_propagates_integrity_error(self):
        """Unit-level proof that the generic handler does not swallow it."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        with mock.patch.object(
            mod, "build_prior_memory_context",
            side_effect=CognitiveIntegrityError("projection is inconsistent"),
        ):
            with self.assertRaises(CognitiveIntegrityError):
                mod._load_related_candidates(self.store, "text", state_version=0)

    def test_load_related_candidates_degrades_on_ordinary_errors(self):
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        with mock.patch.object(mod, "build_prior_memory_context", side_effect=RuntimeError("boom")):
            self.assertEqual(
                mod._load_related_candidates(self.store, "text", state_version=0), [],
            )
        with mock.patch.object(
            mod, "build_prior_memory_context",
            side_effect=PriorMemoryContextError("bad record"),
        ):
            self.assertEqual(
                mod._load_related_candidates(self.store, "text", state_version=0), [],
            )

    def test_resolve_revision_target_propagates_integrity_error(self):
        """Unit-level proof that the revision resolver never downgrades it to
        RevisionTargetError (which the caller would treat as 'store as new')."""
        from unittest import mock
        import qqbot_host.conversation_intake as mod
        decision = new_decision(action="revise", reason="r", summary="s",
                                target_memory_id="m", target_claim_id="c")
        with mock.patch.object(
            mod, "resolve_accepted_claim_reference",
            side_effect=CognitiveIntegrityError("lineage inconsistent"),
        ):
            with self.assertRaises(CognitiveIntegrityError):
                mod.resolve_revision_target(self.store, decision, state_version=0)
            # Explicitly NOT the degradable error type.
            try:
                mod.resolve_revision_target(self.store, decision, state_version=0)
            except CognitiveIntegrityError:
                pass
            except mod.RevisionTargetError:  # pragma: no cover - must not happen
                self.fail("integrity error was downgraded to a reversible target error")


class RecordingProvider(FakeProvider):
    def __init__(self):
        super().__init__(new_decision())
        self.seen_related = None

    def decide(self, text, related, **kw):
        self.seen_related = list(related)
        return super().decide(text, related, **kw)


if __name__ == "__main__":
    unittest.main()
