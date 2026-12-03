"""Replaceable semantic (vector) retrieval for accepted memories.

Architecture boundary (2026-12-01):
- the CSD core defines a small ``EmbeddingProvider`` protocol; it never depends
  on Ollama, AstrBot, FAISS, or any third-party vector library;
- ``OllamaEmbeddingProvider`` is one adapter implementation using only the
  Python standard library (urllib) against the local Ollama HTTP API;
- ``SemanticRetriever`` scores candidate memories by cosine similarity and
  returns provenance-preserving results. It is *advisory*: it never decides
  what is true and never writes CSD state.

Evidence grounding and the read-only boundary are unchanged: vector hits still
carry the same accepted-memory records with full lineage. Lexical retrieval
remains the auditable fallback when no provider is available.
"""

from __future__ import annotations

import json
import math
from typing import Any, Mapping, Protocol, Sequence
from urllib import error, request


class EmbeddingError(RuntimeError):
    """An embedding provider could not produce a usable vector."""


class EmbeddingProvider(Protocol):
    """Replaceable text -> vector contract."""

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]: ...


class OllamaEmbeddingProvider:
    """Standard-library-only Ollama embedding adapter.

    Defaults match the owner's existing AstrBot setup: nomic-embed-text
    (768 dims) at http://localhost:11434. No new dependency is introduced.
    """

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "nomic-embed-text",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise EmbeddingError("base_url must be an http(s) URL")
        if not isinstance(model, str) or not model.strip():
            raise EmbeddingError("model must be a non-empty string")
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise EmbeddingError("timeout_seconds must be positive")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = float(timeout_seconds)

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        if not isinstance(texts, Sequence) or isinstance(texts, (str, bytes)):
            raise EmbeddingError("texts must be a sequence of strings")
        vectors: list[tuple[float, ...]] = []
        for text in texts:
            if not isinstance(text, str) or not text.strip():
                raise EmbeddingError("each text must be non-empty")
            vectors.append(self._embed_one(text))
        return vectors

    def _post(self, endpoint: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        data = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
        req = request.Request(
            f"{self.base_url}{endpoint}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self.timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise EmbeddingError(f"Ollama embedding unavailable: {exc}") from exc
        if not isinstance(body, Mapping):
            raise EmbeddingError("Ollama response is not an object")
        return body

    def _embed_one(self, text: str) -> tuple[float, ...]:
        # Ollama exposes two embedding APIs. Newer builds use /api/embed with
        # "embeddings"; some local builds return an empty list there while the
        # older /api/embeddings with "embedding" works. Try both, in order.
        payload = {"model": self.model, "prompt": text}
        vector: Any = None
        try:
            body = self._post("/api/embed", payload)
            embeddings = body.get("embeddings")
            if isinstance(embeddings, list) and embeddings:
                vector = embeddings[0]
        except EmbeddingError:
            vector = None
        if vector is None:
            body = self._post("/api/embeddings", payload)
            candidate = body.get("embedding")
            if isinstance(candidate, list) and candidate:
                vector = candidate
        if not isinstance(vector, list) or not vector:
            raise EmbeddingError("Ollama response has no embeddings")
        try:
            result = tuple(float(v) for v in vector)
        except (TypeError, ValueError) as exc:
            raise EmbeddingError("Ollama embedding vector is not numeric") from exc
        if not all(math.isfinite(v) for v in result):
            raise EmbeddingError("Ollama embedding vector has non-finite values")
        return result


class DeterministicEmbeddingProvider:
    """Offline, deterministic provider for tests and graceful degradation.

    NOT semantic: hashes tokens into a fixed-width vector. It exists so the
    pipeline can be exercised without Ollama and so callers have a fail-safe.
    """

    def __init__(self, dimensions: int = 64) -> None:
        if not isinstance(dimensions, int) or dimensions <= 0:
            raise EmbeddingError("dimensions must be a positive integer")
        self.dimensions = dimensions

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        import hashlib
        result: list[tuple[float, ...]] = []
        for text in texts:
            if not isinstance(text, str):
                raise EmbeddingError("each text must be a string")
            vec = [0.0] * self.dimensions
            tokens = text.casefold().split()
            for token in tokens:
                bucket = int.from_bytes(
                    hashlib.sha256(token.encode("utf-8")).digest()[:4], "big"
                ) % self.dimensions
                vec[bucket] += 1.0
            norm = math.sqrt(sum(v * v for v in vec))
            result.append(tuple(v / norm for v in vec) if norm else tuple(vec))
        return result


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Pure-python cosine similarity; fails closed on mismatched dimensions."""
    if len(a) != len(b):
        raise EmbeddingError("vector dimensions differ")
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def memory_text(memory: Mapping[str, Any]) -> str:
    """Build the text embedded for a memory (content + claim texts)."""
    parts: list[str] = []
    content = memory.get("content")
    if isinstance(content, str):
        parts.append(content)
    claims = memory.get("claims")
    if isinstance(claims, list):
        for claim in claims:
            if isinstance(claim, Mapping) and isinstance(claim.get("text"), str):
                parts.append(claim["text"])
    return "\n".join(parts)


def rank_by_semantic_similarity(
    query: str,
    memories: Sequence[Mapping[str, Any]],
    provider: EmbeddingProvider,
    *,
    min_score: float = 0.0,
) -> list[tuple[Mapping[str, Any], float]]:
    """Return memories scored by cosine similarity, highest first.

    Ollama/embedding failures propagate as EmbeddingError so the caller can
    fall back to lexical retrieval. Results keep the original memory mapping
    (with its full provenance) alongside the advisory score.
    """
    if not isinstance(query, str) or not query.strip():
        raise EmbeddingError("query must be non-empty")
    if not isinstance(min_score, (int, float)) or not -1.0 <= min_score <= 1.0:
        raise EmbeddingError("min_score must be in [-1, 1]")
    if not memories:
        return []
    texts = [query] + [memory_text(m) for m in memories]
    vectors = provider.embed(texts)
    query_vec = vectors[0]
    scored: list[tuple[Mapping[str, Any], float]] = []
    for memory, vector in zip(memories, vectors[1:]):
        score = cosine_similarity(query_vec, vector)
        if score >= min_score:
            scored.append((memory, score))
    scored.sort(key=lambda item: (-item[1], str(item[0].get("memory_id", ""))))
    return scored
