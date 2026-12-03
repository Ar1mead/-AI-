# ADR 0004 — Revision Retrieval and Preference Coexistence

- Status: **accepted** (owner decision, 2026-11-30)
- Date: 2026-11-30
- Scope: how revised memories are presented and how apparently different preferences are treated
- Depends on: [ADR 0003](0003-memory-revision-identity-and-granularity.md)
- Related: [Memory lifecycle and revision contract](../design/memory-lifecycle-and-revision-contract.md)
- Does not decide the remaining lifecycle questions (consolidation trigger, salience decay, privacy inheritance, erasure, diary isolation, policy ownership).

## Context

ADR 0003 established that a correction is an appended memory that revises an exact prior claim, and that the prior claim is preserved. This leaves two practical questions:

1. when several corrections form a chain (original → correction 1 → correction 2), which statement is presented as the answer;
2. how to treat a new preference statement that seems to differ from an existing one.

The owner rejected a simplistic "mark conflict as pending" rule and gave more precise guidance.

## Decision

### 1. Current view by default, full chain on demand

- Ordinary retrieval (`get_memories`, current-view queries) returns the **latest** statement in a revision chain as the current answer.
- Historical/deep retrieval must be able to return the **full chain** (original plus every correction), with the `revises` links explicit and chronological order preserved.
- The system must not blend old and current statements into one answer by default, nor overwrite the old ones.

This is the "current view vs historical view" distinction already anticipated in the lifecycle contract, now confirmed for revision chains.

### 2. Apparently different preferences are not assumed to conflict

When a new preference statement is encountered, the system must first compare it with existing memories on the same topic:

- **If both can be true together** (e.g. "prefers a quiet corner" and "prefers a window seat" can both hold, depending on context/mood), keep both as coexisting preferences. Do not force a winner.
- **If they are genuinely mutually exclusive**, the system must **ask the user** for clarification. It must not silently pick one, silently average them, or merely mark them "pending" and move on.
- A new statement is normally understood in relation to earlier ones on the same topic; the link between them should be recorded even when they coexist.

Automatic conflict adjudication by the model is not authorized by this decision. "More evidence wins" and "newest wins" were explicitly not selected.

## Consequences

Positive:
- ordinary answers stay current and coherent without erasing history;
- deep exploration can show how an understanding changed over time;
- avoids the common failure of treating contextual preferences as contradictions;
- keeps the user in the loop for genuinely ambiguous cases.

Trade-offs:
- requires a representation of "same topic / related to" links between coexisting claims, not just `revises` links;
- requires a clarification interaction path when a real contradiction is detected (not implemented by this ADR);
- "latest wins" in the current view needs a deterministic definition of chain ordering (by revision relation, not by insertion order alone).

## Scope boundaries

This ADR does **not** authorize:
- a model deciding that two preferences conflict and resolving it without asking;
- consolidating coexisting preferences into a single synthesized preference;
- changing the immutable event log;
- implementing the clarification UX or a real deliberator (that is a separate slice).

## Revisit conditions

Reconsider if:
1. genuine contradictions are frequently misdetected as coexistence in practice;
2. the "ask the user" path proves unusable in a non-interactive runtime;
3. a later self-model contract defines a different authoritative notion of current preference.

Any revisit requires a new ADR.
