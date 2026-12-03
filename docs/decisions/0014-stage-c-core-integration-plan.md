# ADR 0014 — Stage C Core Integration: Plan and Step 1 (Schema v7)

- Status: **accepted** (owner decision, 2026-12-03)
- Date: 2026-12-03
- Scope: wiring Stage C's pure-logic modules into CSD authoritative storage
- Depends on: ADR 0013 (Stage C core logic), cross-episode evidence contract §8
- Owner delegated technical direction ("你看着弄")

## Context

Stage C left four pure-logic modules (preference reducer, affect snapshot,
evidence-sufficiency gate, goal terminal transitions) that are tested but not
reachable from a running system: they are not authoritative CSD state and do
not survive Recovery. To satisfy Stage C's exit condition, accepted preference
state must become immutable events + projections + Recovery replay.

An exhaustive code survey (Explore agent) established that ONE authoritative
event family requires, using motivation as the template:
- a new mixin of ~13 methods (validate proposal, prepare decision, apply
  decision with recomputation, projection dispatch, evaluate, read APIs,
  projection consistency, replay count);
- **20+ edits in cognitive.py** — two allowlists, proposal-type chronology set,
  decision-causality pairing table, two separate decision-field/identity tables
  (one in `_validate_event_local_shape`, a second in `get_event`), projection
  dispatch, replay context, Recovery clear/replay/count sets, reserved event-id
  prefixes, source checks, and state snapshots;
- 3 projection tables + a schema migration;
- full adversarial tests (tamper, identity replay, Recovery, projection drift).

The design contract (§3.8, §8, line ~419) requires preference/self-model, goal
outcome, and affect to be **separate** event families — they must not be merged
into one generic reducer or the existing memory DECISION_EVENT.

## Decision

### 1. Sequence: one family at a time, preference first

Integrate the preference/self-model revision family first — it is Stage C's core
and the anchor for affect and goal state. Goal/affect families follow by
copying the template. Never batch all families in one edit.

### 2. Small steps, full-suite gate after each

Each step is followed by the full test suite (855 tests at time of writing).
A step that breaks the suite is fixed before the next step begins.

### 3. Step 1 (done): schema v6 → v7

- `SCHEMA_VERSION` 6 → 7.
- New `if version == 6:` migration creating `preference_proposals`,
  `preference_versions`, `preferences`, using `CREATE TABLE IF NOT EXISTS` so
  historical migration tests that rewind `user_version` on a v7-created
  database stay valid.
- Tests with hardcoded v6 final-version assertions updated to v7.
- Result: full suite green; new table structure verified.

### 4. Steps 2 (done): preference family mixin + wiring

- `core/csd/preference_revision.py` implements `CognitivePreferenceMixin` with
  the full contract: proposal validation, authoritative decision preparation
  (using `evidence_sufficiency.py` and `preference_state.py` as the reducer),
  decision application with full recomputation-and-compare, projection dispatch,
  `evaluate_preference_proposal`, read APIs, and projection consistency.
- cognitive.py was wired at 21 sites (imports, class MRO, reserved event-id
  prefix, both allowlists, source checks, proposal chronology set, causality
  pairing table, proposal identity precheck, local-shape proposal branch, both
  decision-type sets, both identity maps, both decision-field tables, decision
  history branch, projection dispatch, replay context, Recovery clear/replay/
  count sets, state snapshot counts).
- Three implementation hazards were found and fixed:
  1. Circular import: `preference_state.py` / `preference_revision.py` must NOT
     import `cross_episode_proposals` (it imports accepted_claim_references ->
     cognitive -> this mixin). Domain whitelists are declared inline in
     `preference_state.py` as the single source.
  2. Calling `_assert_preference_projection_consistent` from the decision-history
     branch recursed through `get_event`; removed (evaluate path already asserts).
  3. `PREFERENCE_DECISION_EVENT` must be in the event-number computation set
     because its event_id carries a decision sequence number.
- Five end-to-end integration tests pass: proposal->decision->projection->read;
  single-evidence rejection; revision with preserved history; **Recovery replay
  equality**; payload immutability. Full suite green (847 stable tests).

### 5. Step 3 (done): goal terminal-outcome family

- Schema v7 -> v8 with `goal_terminal_proposals`, `goal_terminal_outcomes`,
  `goal_terminal_current` (all `CREATE TABLE IF NOT EXISTS`).
- `core/csd/goal_terminal_revision.py` implements `CognitiveGoalTerminalMixin`
  (11 methods) following the preference contract. It records a REASONED
  terminal decision (satisfied/abandoned/superseded/revision) backed by
  `resolution` interaction evidence, reusing `goal_terminal.py` as reducer.
  Per design contract §3.14 it is a SEPARATE family: it never mutates the
  originating goals/goal_versions projection (the integration test asserts
  the goal stays `candidate` after a `satisfied` outcome).
- cognitive.py wiring at 21 sites (same enumerated set as preference).
- Three new implementation details found:
  1. goal_json field mapping: statement<-desired_condition, criterion<-
     success_condition, scope<-rationale, origin_refs<-origin_signal_refs.
  2. `resolution` interaction evidence must have `meaningful_alternatives=false`
     (that flag is reserved for voluntary_selection).
  3. goals table has no `state_version` column; query `goal_json` directly.
- Five integration tests pass: satisfied decision (goal projection unchanged),
  no-evidence rejected at submit, superseded needs successor, revision keeps
  history, Recovery replay equality. Full suite green (852 stable tests).

### 6. Step 4 (done): affect read interface — Stage C complete

An important architectural finding: affect did NOT need a new event family.
`affect` is already a signal kind in the authoritative motivation event family
(valid proposal/decision/projection/Recovery). Replicating the preference
template would have duplicated the same state in a second authority path and
created inconsistency risk. The only missing piece was the read interface
listed in `docs/design/csd-state-authority-boundary.md`: `get_affect_and_drives()`.

- `CognitiveMemoryStore.get_affect_and_drives()` reads accepted motivation
  signals inside one integrity-checked read transaction, aggregates them via
  `build_affect_snapshot()` (affect / drives / stable tendencies), and returns
  the payload with `affect_is_transient=True`.
- It deliberately does NOT change `get_life_signal_snapshot()`'s strict field
  set `{state_version, signals, goals}` — `core/life_engine/csd_adapter.py`
  checks that set exactly and would break.
- Five integration tests pass: empty state, affect signal grouped as transient,
  interest grouped as stable tendency, source_version equals authoritative
  state version, Life snapshot field set unchanged. Full suite green
  (857 stable tests).

### 7. Stage C is now complete

All three state categories have an authoritative path: preference (own event
family), goal terminal outcome (own event family), and affect/drive (read view
over the already-authoritative motivation family). Next: Stage D — deliberation
and self-initiated activity (including optional self-initiated writing/diary).

## Consequences

Positive: a safe, verifiable path into the highest-risk part of the codebase;
the schema is forward-ready with empty projection tables.

Trade-offs: the three new tables exist but are unused until later steps; the
work spans multiple sessions by design rather than one risky big-bang edit.

## Revisit conditions

If the 20-site wiring reveals a cleaner hook (e.g. a future generic registry),
record that as a new ADR before refactoring — do not silently deviate from the
enumerated-site discipline, since omissions are the primary failure mode here.
