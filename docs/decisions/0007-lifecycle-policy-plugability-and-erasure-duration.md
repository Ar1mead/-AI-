# ADR 0007 — Lifecycle Policy Is Replaceable; Erasure Duration Is Six Months

- Status: **accepted** (owner decision, 2026-11-30)
- Date: 2026-11-30
- Scope: where lifecycle rules live, and the concrete idle duration before physical erasure
- Depends on: ADR 0003, 0004, 0005, 0006
- Related: [Memory lifecycle and revision contract](../design/memory-lifecycle-and-revision-contract.md)

## Context

Two decisions remain from the lifecycle contract: whether the lifecycle rules are hard-coded in the core or replaceable, and the concrete duration that gates stage-2 erasure from ADR 0005.

## Decision

### 1. Lifecycle rules are a replaceable module

The lifecycle policies (fade thresholds, grouping rules, privacy defaults) live behind a replaceable interface, not hard-coded in the CSD core:

- the core enforces the *authority and immutability* invariants (append-only history, CSD-owned state transitions, never replaying side effects);
- the *policy* (what counts as trivial, how long before erasure, how to group topics) is injected and replaceable;
- swapping a policy must not require changing core storage/recovery code.

This matches the project's consistent "replaceable adapters/providers" architecture.

### 2. Erasure idle duration = six months

The concrete duration before a still-trivial memory may be physically erased is **six months (180 days)** of no re-mention/re-trieval, combined with a low importance weight per ADR 0005.

- this is an upper-gate, not an automatic trigger: both conditions plus an explicit erasure decision are still required;
- the duration belongs to the replaceable lifecycle policy (decision 1), so it can be revised without core changes;
- physical erasure mechanism itself (how to purge immutable-log content, backups, replicas) remains a separate unresolved implementation gate — this ADR sets the time, not the deletion engineering.

## Consequences

Positive:
- policy experimentation does not risk the core;
- six months is a concrete, reviewable value that is long enough to avoid acting on temporary disinterest.

Trade-offs:
- six months may be too aggressive for rarely-revisited but important facts — mitigated by the low-weight requirement and the ability to replace the policy;
- a replaceable policy interface adds a layer of indirection.

## Scope boundaries

This ADR does not implement the erasure mechanism, does not authorize erasing correction-chain memories, and does not set other thresholds (importance weight value, grouping similarity) — those remain with the replaceable policy and future review.

## Revisit conditions

Reconsider the duration if observed forgetting behavior shows wrong deletions, or if a user-configurable retention setting is introduced. Any revisit of core/policy split requires a new ADR.
