# ADR 0008 — Hybrid Lexical + Semantic Retrieval, Replaceable Embedding Provider

- Status: **accepted** (owner decision, 2026-12-01)
- Date: 2026-12-01
- Scope: prior-memory context selection for accepted memories
- Related: [Memory retrieval contract](../design/memory-retrieval-contract.md), [Autonomous life and self-development](../design/autonomous-life-and-self-development.md)
- Does not decide a production vector store, index persistence, or a reranker.

## Context

The first memory selector was deterministic Unicode lexical overlap (8 items /
8000 chars). The owner reported that surfaced memories were often irrelevant
("一堆返回的不搭边"), and that the 8/8000 cap was too restrictive.

The owner already runs Ollama locally with `nomic-embed-text` (768 dims) via
AstrBot's livingmemory plugin. Crucially, the owner asked that the model first
summarise/score memories, then use the local embedding model.

A hard constraint: QQBOT's core must stay independent of AstrBot, DSH,
SurfCore, and any third-party vector library. The existing provider-neutral
architecture must be preserved.

## Decision

### 1. Two retrieval paths, fused

- **Lexical path** (existing): case-insensitive token overlap, auditable and
  deterministic. Retained as the safety baseline.
- **Semantic path** (new): cosine similarity over embeddings, widening recall
  to semantically related memories whose wording differs from the query.
- The two rankings are merged with **reciprocal-rank fusion (RRF, k=60)**,
  which does not assume the two score scales are comparable. Every returned
  memory records which path(s) surfaced it via a `retrieval` field.

### 2. Replaceable embedding provider, core stays clean

- The core defines an `EmbeddingProvider` protocol only.
- `OllamaEmbeddingProvider` is an **adapter** using only the standard library
  (`urllib`) against `http://localhost:11434`, model `nomic-embed-text`.
  No numpy / faiss / sentence-transformers dependency is added to QQBOT.
- It supports both Ollama endpoints (`/api/embed` and the older
  `/api/embeddings`), automatically falling back when one returns nothing.
- `DeterministicEmbeddingProvider` exists for offline tests and graceful
  degradation.
- Streaming/failure: embedding failures propagate to the caller, which may
  fall back to lexical-only retrieval. The core never silently degrades
  provenance.

### 3. Model-led scoring first, embedding second

The owner's ordering is honoured: a model may first summarise/score which
memories matter; embeddings then refine/recall. This ADR implements the
embedding seam; a model-led scorer is a separate provider behind the same
replaceable boundary.

### 4. Limits widened and configurable

- `DEFAULT_MAX_ITEMS` 8 → **20**; `DEFAULT_TOTAL_CHARS` 8000 → **16000**.
- Both remain explicit parameters with validation; callers can narrow them for
  a smaller model context budget. No "unlimited" mode is authorized (too much
  context dilutes attention).

## Consequences

Positive:
- semantically related memories are no longer missed just because the words
  differ;
- the auditable lexical path remains, and both paths carry full provenance;
- no new runtime dependency; Ollama is reused from the owner's existing setup;
- Ollama can be off — lexical retrieval and all tests still work.

Trade-offs:
- `nomic-embed-text` is optimised for English; observed Chinese short-query
  similarity can be noisy (e.g. an unrelated item scored highly). RRF fusion
  and the auditable lexical path mitigate this; a better multilingual model
  can be swapped in later via the provider.
- Vector ranking is advisory, never authoritative; it must not be treated as
  proof or as a reason to accept memory.

## Scope boundaries / non-claims

- No vector index persistence; embeddings are computed per selection call.
- No reranker is wired (the owner's livingmemory has one, but QQBOT does not
  import it).
- This does not make retrieval "semantic truth" — it is recall improvement
  over immutable, provenance-bearing accepted memories.

## Revisit conditions

Reconsider if a better multilingual embedding model is available, if memory
volume makes per-call embedding too slow, or if a persistent vector index is
justified. Any index must preserve the same provenance and read-only boundaries.
