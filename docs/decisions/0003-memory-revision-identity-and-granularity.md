# ADR 0003 — Memory Revision Identity and Granularity

- Status: **accepted** (owner decision, 2026-11-30)
- Date: 2026-11-30
- Scope: accepted-memory correction/revision in the cognitive-memory slice
- Related: [Memory lifecycle and revision contract](../design/memory-lifecycle-and-revision-contract.md), [CSD state authority boundary](../design/csd-state-authority-boundary.md), [ADR 0001](0001-repository-scope.md)
- Does not decide the other open lifecycle questions (conflict retrieval, consolidation trigger, salience decay, privacy inheritance, erasure, diary isolation, policy ownership).

## Context

The prototype can create, accept, retrieve and recover memories, but it cannot yet handle a memory later becoming inaccurate. The lifecycle contract lists ten open decisions that must be resolved before revision can be implemented. Two of them are foundational because they determine the data model:

1. whether a revised memory keeps its identity or becomes a new memory;
2. whether revision applies to a whole memory or to an individual claim.

The owner was offered three framings for question 1 (same-ID new version; new memory with the old marked superseded; or append a new memory that explicitly corrects the old while keeping both). The owner chose the third, in concrete terms: "write that the user once preferred a window seat, then later found out they actually prefer a quiet corner" — both statements remain as history.

## Decision

### 1. Revision is an appended correction, not an in-place change

When an accepted memory is corrected:

- the previously accepted memory record is **preserved unchanged** — it is not overwritten, re-labelled void, or removed from history;
- a **new accepted memory** is appended through the normal CSD authority path;
- the new memory carries an explicit `revises` relation pointing at the exact prior memory (and claim) it corrects;
- the relation is durable, auditable, and replayed identically by Recovery;
- normal retrieval may prefer the newer correction, but historical retrieval can still return the earlier statement, with the revision relation made explicit.

This records the *change in understanding itself* as part of the individual's history, which matches the project's continuity goal. It is not "same-ID versioning" and it is not "old memory invalidated" — it is a chronological correction chain.

### 2. Revision granularity is claim-level

A correction targets the specific claim that is wrong, not necessarily the whole memory:

- a memory may hold several claims; only the inaccurate claim is revised;
- unaffected claims keep their text, epistemic type, evidence links, and provenance;
- a correction must reference the exact `memory_id` + `claim_id` being revised;
- each new claim version keeps its own evidence and may narrow the original statement (e.g. "prefers quiet" → "prefers quiet when choosing a restaurant table");
- revisions must not silently rewrite the evidence or epistemic label of claims that were not targeted.

## Consequences

Positive:
- preserves the full history of what the individual believed and when it changed;
- avoids entangling correct claims in a correction of one wrong claim;
- fits the existing grounded-memory v2 model, where memories already contain atomic claims with exact evidence locators;
- Recovery can reconstruct the correction chain from the immutable event log.

Trade-offs:
- one real-world fact may produce several memory records; readers must follow the `revises` relation to find the current statement;
- "current view" retrieval needs a rule for which correction wins when chains branch (deferred to the conflict-retrieval decision);
- storage grows with each correction (acceptable for a research prototype; no retention policy is implied by this ADR).

## Scope boundaries

This ADR does **not** authorize:

- automatic conflict resolution — conflicting corrections remain visible and unresolved;
- a preference/self-model reducer that rewrites identity state;
- model-generated corrections accepted without CSD's own evaluation path;
- erasure of historical records or backups;
- diary storage or privacy-scope inheritance.

## Revisit conditions

Reconsider this decision if:
1. the conflict-retrieval decision makes chained corrections ambiguous in practice;
2. claim-level revision proves incompatible with the grounded-memory v2 claim schema after implementation;
3. storage/retrieval cost becomes material at realistic event volumes;

Any revisit requires a new ADR, not an in-place amendment to this one.
