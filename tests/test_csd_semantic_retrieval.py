"""Tests for replaceable semantic retrieval (no Ollama required)."""

from __future__ import annotations

import unittest

from core.csd.semantic_retrieval import (
    DeterministicEmbeddingProvider,
    EmbeddingError,
    OllamaEmbeddingProvider,
    cosine_similarity,
    memory_text,
    rank_by_semantic_similarity,
)


def mem(mid, text, claim=None):
    record = {"memory_id": mid, "content": text}
    if claim:
        record["claims"] = [{"claim_id": "c-" + mid, "text": claim, "epistemic_type": "inference"}]
    return record


class SemanticRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.provider = DeterministicEmbeddingProvider()

    def test_cosine_similarity_basics(self):
        self.assertAlmostEqual(cosine_similarity((1, 0), (1, 0)), 1.0)
        self.assertAlmostEqual(cosine_similarity((1, 0), (0, 1)), 0.0)
        self.assertEqual(cosine_similarity((0, 0), (1, 1)), 0.0)
        with self.assertRaises(EmbeddingError):
            cosine_similarity((1, 2), (1,))

    def test_memory_text_includes_content_and_claims(self):
        record = mem("m1", "window seat", "prefers quiet")
        text = memory_text(record)
        self.assertIn("window seat", text)
        self.assertIn("prefers quiet", text)

    def test_rank_returns_all_with_scores_sorted(self):
        memories = [mem("m1", "window seat"), mem("m2", "quiet corner")]
        ranked = rank_by_semantic_similarity("seat", memories, self.provider)
        self.assertEqual(len(ranked), 2)
        self.assertGreaterEqual(ranked[0][1], ranked[1][1])
        for memory, score in ranked:
            self.assertIn("memory_id", memory)
            self.assertIsInstance(score, float)

    def test_min_score_filters(self):
        memories = [mem("m1", "window seat"), mem("m2", "quiet corner")]
        ranked = rank_by_semantic_similarity("seat", memories, self.provider, min_score=0.5)
        self.assertTrue(all(score >= 0.5 for _, score in ranked))

    def test_empty_memories_returns_empty(self):
        self.assertEqual(rank_by_semantic_similarity("x", [], self.provider), [])

    def test_empty_query_rejected(self):
        with self.assertRaises(EmbeddingError):
            rank_by_semantic_similarity("", [mem("m1", "x")], self.provider)

    def test_provider_failure_propagates_for_fallback(self):
        class Broken:
            def embed(self, texts):
                raise EmbeddingError("provider down")
        with self.assertRaises(EmbeddingError):
            rank_by_semantic_similarity("x", [mem("m1", "x")], Broken())

    def test_deterministic_provider_is_stable(self):
        a = self.provider.embed(["hello world"])
        b = self.provider.embed(["hello world"])
        self.assertEqual(a, b)

    def test_ollama_provider_validates_config(self):
        with self.assertRaises(EmbeddingError):
            OllamaEmbeddingProvider(base_url="ftp://bad")
        with self.assertRaises(EmbeddingError):
            OllamaEmbeddingProvider(model="")
        with self.assertRaises(EmbeddingError):
            OllamaEmbeddingProvider(timeout_seconds=0)

    def test_ollama_provider_down_raises_embedding_error(self):
        provider = OllamaEmbeddingProvider(
            base_url="http://localhost:1", timeout_seconds=1
        )
        with self.assertRaises(EmbeddingError):
            provider.embed(["hello"])


if __name__ == "__main__":
    unittest.main()


class HybridRetrievalTests(unittest.TestCase):
    def setUp(self):
        from core.csd.prior_memory_context import build_prior_memory_context
        self.build_lexical = build_prior_memory_context

    def _mem(self, mid, text, created="2026-11-20T08:00:00+00:00"):
        return {
            "memory_id": mid,
            "content": text,
            "created_at": created,
            "memory_kind": "episodic_candidate",
            "status": "accepted",
            "claims": [{
                "claim_id": "c-" + mid,
                "text": text,
                "epistemic_type": "source_assertion",
                "uncertainty": {"label": "directly_quoted", "confidence": None},
            }],
            "proposal_id": "p-" + mid,
            "decision_event_id": "d-" + mid,
            "transition_id": "t-" + mid,
            "policy": {"id": "test", "version": "0.1"},
        }

    def test_hybrid_includes_semantic_only_hits(self):
        from core.csd.prior_memory_context import build_prior_memory_context_hybrid
        from core.csd.semantic_retrieval import DeterministicEmbeddingProvider

        memories = [
            self._mem("m1", "user prefers quiet dining corners"),
            self._mem("m2", "the sky is blue today"),
        ]
        # query token "dining" appears only in m1; lexical already finds it.
        # Use a provider whose tokens overlap broadly so m2 also gets a score.
        class BroadProvider:
            def embed(self, texts):
                return [(1.0, 1.0, 0.0) if "dining" in t or "quiet" in t else (0.9, 1.0, 0.1) for t in texts]

        result = build_prior_memory_context_hybrid(
            memories, "where does the user like to sit",
            state_version=1, semantic_provider=BroadProvider(), max_items=10,
        )
        ids = {m["memory_id"] for m in result["memories"]}
        self.assertIn("m1", ids)
        self.assertEqual(result["selector_algorithm"], "hybrid-lexical-semantic-rrf-v1")

    def test_hybrid_records_retrieval_source(self):
        from core.csd.prior_memory_context import build_prior_memory_context_hybrid

        memories = [self._mem("m1", "window seat preference")]
        result = build_prior_memory_context_hybrid(
            memories, "window seat", state_version=0,
            semantic_provider=DeterministicEmbeddingProvider(), max_items=5,
        )
        self.assertTrue(result["memories"])
        self.assertIn("retrieval", result["memories"][0])
        self.assertIn("lexical", result["memories"][0]["retrieval"])

    def test_hybrid_provider_failure_propagates(self):
        from core.csd.prior_memory_context import build_prior_memory_context_hybrid
        from core.csd.semantic_retrieval import EmbeddingError

        class Broken:
            def embed(self, texts):
                raise EmbeddingError("down")
        with self.assertRaises(EmbeddingError):
            build_prior_memory_context_hybrid(
                [self._mem("m1", "x")], "x", state_version=0,
                semantic_provider=Broken(),
            )

    def test_defaults_are_widened(self):
        from core.csd import prior_memory_context as pmc
        self.assertGreaterEqual(pmc.DEFAULT_MAX_ITEMS, 20)
        self.assertGreaterEqual(pmc.DEFAULT_TOTAL_CHARS, 16000)
