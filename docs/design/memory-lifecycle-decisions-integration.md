# Memory lifecycle decisions — integrated behaviour

> Status: **owner decisions 0003–0007, integrated narrative**
> Purpose: explain how the seven ADRs work together, in plain terms, and what is
> implemented today vs still pending.
> This document does not introduce new decisions.

## 1. The five behaviours the owner asked for

The owner made ten decisions across ADR 0003–0007. Together they describe a
memory system that behaves like this:

1. **Corrections are history, not overwrites.** If the individual once recorded
   "user likes the window seat" and later learns "actually prefers a quiet
   corner", BOTH statements remain. The new one carries a `revises` link to the
   old one. (ADR 0003)
2. **Current view by default, full history on request.** Ordinary answers use
   the latest statement; a deeper conversation can expand the whole chain.
   (ADR 0004)
3. **Different preferences are not assumed to conflict.** "Likes the corner"
   and "likes the window seat" can coexist. Only genuinely exclusive claims
   are escalated — and the answer is to **ask the user**, never auto-adjudicate.
   (ADR 0004)
4. **Related memories are grouped by topic; originals are never compressed
   away.** Grouping is organisational. (ADR 0006)
5. **Trivial things fade, and only much later can be erased.** Fade = still
   stored, just not surfaced. Erase (physical) requires BOTH a low importance
   weight AND six months of no re-mention, plus an explicit decision.
   (ADR 0005, 0007)
6. **Meaningful history is never erased.** The append-only protection exists to
   preserve corrections and how understanding changed — NOT to protect
   worthless trivia. (ADR 0005, owner clarification)
7. **The individual's diary is separate, and privacy is its own call.** The
   AI-authored diary is stored apart; derived memories default to the source's
   privacy but the AI may choose to share. (ADR 0006)

## 2. A worked example

Timeline:

- **Day 1** — observation: "user chose the window seat." CSD accepts a memory
  with claim `c-window` (source assertion) and its evidence.
- **Day 20** — a later observation suggests a quiet corner. `build_memory_revision()`
  checks that `c-window` is an accepted claim at the current state version and
  produces a proposal with `revises → (memory-1, c-window)` and a new claim
  `c-corner`. Nothing is written by the builder.
- **Day 20 (later)** — CSD (in a future slice) evaluates the proposal under its
  own authority: re-validates the target against the historical prefix, then
  accepts. Both memories now exist, linked as a chain.
- **Normal chat** — `current_claim_view(memories, topic_claim_id="c-window")`
  returns `c-corner`. `revision_chain(...)` returns `[c-window, c-corner]`.
- **Day 30** — the user says they also like the window seat sometimes. Since
  the two preferences can coexist, both are kept and grouped under topic
  `seating` by `group_by_topic()`.
- **Day 200** — a low-weight seating aside has not been mentioned in 180 days.
  `evaluate_fade()` marks it as fade candidate. It stays fully stored.
- **Much later** — physical erasure *could* be considered for still-trivial
  content, but the erasure mechanism itself is not implemented and remains a
  separate engineering gate.

## 3. What exists now (implemented, tested)

| Capability | Module | Tests |
|---|---|---|
| Build a claim-level revision proposal, digest-bound to the target | `core/csd/memory_revision.py::build_memory_revision` | 11 |
| Verify a durable revision payload was not tampered with | `::verify_revision_proposal` | (included) |
| Current view / full chain of a revision lineage; fails closed on forks/cycles | `::current_claim_view`, `::revision_chain` | 8 |
| Two-signal fade decision (low weight AND long idle), protected memories never fade | `core/csd/forgetting.py::evaluate_fade` | 12 |
| Replaceable lifecycle policy, six-month default, topic grouping keeping all originals | `core/csd/lifecycle_policy.py` | 7 |
| CSD-authoritative revision: submit -> decide -> accepted memory with `revises` -> Recovery | `core/csd/cognitive.py` + `memory_revision.py::build_revision_proposal_event` | 3 (end-to-end) |

**CSD authority integration is DONE (2026-12-01).** A revision is a normal
grounded-memory proposal with `operation="revise"` and an extra `revises` link
to the exact accepted claim. No schema migration was needed: no new event
family or table was introduced — the existing grounded proposal/decision/
projection/Recovery machinery is reused. Crucially, **evidence grounding is
not relaxed**: every revision still needs a real text span from a NEW
observation (owner decision), and at decision time CSD re-validates the target
claim against the historical prefix with a digest check. A stale digest is
rejected; build-time checks are never trusted.

Full suite (Python 3.12.15): **729 tests, OK (skipped=10)** at time of writing.

## 4. What is deliberately NOT implemented

These are engineering slices, not open design questions:

- **Physical erasure**: no mechanism purges immutable-log content, backups,
  replicas, or caches. ADR 0007 sets the *time gate*, not the deletion code.
- **Diary storage** and the deliberator that would exercise AI-chosen privacy.
- **Consolidation execution**: `group_by_topic()` only groups; no summarisation
  is generated (and ADR 0006 forbids discarding originals).
- **Topic inference**: `DefaultLifecyclePolicy.topic_of()` reads an explicit
  tag only; it never guesses a topic from content.

## 5. Safety invariants to preserve when integrating later

1. The AI/provider never writes accepted memory — CSD alone decides.
2. Revisions must be re-validated at decision time against the historical
   prefix (`through_sequence`), not trusted from build time.
3. Corrections and their provenance are never erasure candidates.
4. Ambiguous forks or cycles fail closed and are escalated to the user.
5. Any physical erasure design must include backups, replicas, logs, caches
   and derived memories — hiding a row is not erasure.
