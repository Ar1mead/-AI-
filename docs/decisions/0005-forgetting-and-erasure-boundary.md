# ADR 0005 — Forgetting and the Erasure Boundary

- Status: **accepted** (owner decision, 2026-11-30)
- Date: 2026-11-30
- Scope: accessibility decay and physical erasure of low-value ("trivial") memories
- Depends on: [ADR 0003](0003-memory-revision-identity-and-granularity.md), [ADR 0004](0004-revision-retrieval-and-coexistence.md)
- Related: [Memory lifecycle and revision contract](../design/memory-lifecycle-and-revision-contract.md)
- Does not decide exact durations, thresholds, retention/backup expiry mechanics, or diary isolation.

## Context

The lifecycle contract asks how memories are forgotten and distinguishes accessibility decay from physical erasure. The owner added: "some trivial matters can slowly be forgotten over time."

A tension was identified with the project's append-only rule. The owner clarified the boundary precisely:

- "history must not be erased" applies to **corrections of meaningful understanding** — it exists so the system never loses the trace of having once believed something different (ADR 0003);
- physical erasure applies to **trivial, worthless details**, where deleting loses no cognitive value.

These are two different classes with two different rules. The append-only rule is not a blanket ban on all deletion; it protects meaningful cognitive history.

## Decision

### 1. Two-stage forgetting for low-value memories

A memory judged low-salience passes through two stages:

1. **Fade (accessibility decay):** the record stays fully intact and retrievable on demand, but ordinary retrieval stops surfacing it. Reversible.
2. **Erase (physical removal):** after a long, explicitly-defined period, a still-trivial memory is physically removed from storage. Irreversible.

### 2. "Trivial" is determined by two signals together

A memory is a candidate for forgetting only when **both** hold:

- the model assigns it a low importance weight; **and**
- it has not been brought up again for a long time (no recent re-mention/retrieval/use).

Time alone is insufficient (a rarely-mentioned but important fact must not fade). Model weight alone is insufficient. The owner explicitly chose the conjunction.

### 3. The erasure boundary

- **Meaningful cognitive history is never erased**: this includes accepted memories that form part of a correction chain (ADR 0003), the fact that an understanding changed, and the provenance linking a claim to its evidence.
- **Trivial memories may be physically erased** in stage 2, without violating the append-only principle, because they are not part of the individual's meaningful history.
- Erasure must never be used to hide a correction, an error, or a provenance link.

The distinction is by *kind and value* of memory, not a blanket rule about all records.

## Consequences

Positive:
- matches human-like forgetting (trivial things fade and eventually disappear) without losing meaningful growth history;
- keeps storage from growing without bound on worthless detail;
- resolves the apparent conflict between "append-only" and "delete trivial things".

Trade-offs:
- requires an explicit, durable salience/importance signal on memories (not yet present in the prototype);
- requires tracking "last mentioned/used" time;
- requires an explicit, reviewable definition of the long erasure period before erasure is implemented;
- physical erasure needs careful handling so partial/corrupt state cannot cause over-deletion; fail closed.

## Scope boundaries

This ADR does **not** authorize:
- erasing any memory in a correction chain or any provenance-bearing claim;
- choosing the exact duration/threshold (open decision, to be set explicitly);
- implementing the salience scorer or forgetting scheduler;
- deleting diary entries (diary isolation is a separate open decision).

## Revisit conditions

Reconsider if:
1. the importance-weight signal proves unreliable in practice;
2. a user explicitly wants a "never forget anything" mode;
3. legal/privacy requirements force a different erasure policy.

Any revisit requires a new ADR.
