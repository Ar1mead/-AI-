# ADR 0015 — Stage D Core: Wake Opportunities and Self-Initiated Diary

- Status: **accepted** (owner decision, 2026-12-04)
- Date: 2026-12-04
- Scope: Stage D (deliberation and self-initiated activity) first logic slice
- Depends on: Stage D in `docs/architecture/individual-runtime-model.md`,
  `docs/design/motivation-and-life-engine-contract.md`
- Does not wire these into the running LifeEngine (a later, separate step).

## Context

After Stage C, the project's sequence puts Stage D next: wake opportunities
separate from activity selection, internally originated interests/goals, an
optional self-initiated writing activity, and the test that scheduled wake-ups
can produce no activity and no diary entry. `LifeEngine.consider()` exists but
has no notion of a wake opportunity -- who calls it, when, and whether to
decline are all undefined. Diary writing is entirely absent.

## Decision

### 1. Wake opportunity is not an activity (`core/life_engine/wake.py`)

- A `WakeOpportunity` is only a CHANCE to consider acting. It explicitly marks
  `is_activity=False` and `is_diary_entry=False`.
- Whether a wake is worth attending is derived from PERSISTED state
  (unresolved need/curiosity/affect signals, or goals in candidate/active/
  paused state), not a fixed recurring schedule.
- Origin is traceable: `timer_probe`, `internal_impulse`, `external_event`.
  Origin says where the chance came from; it grants no authority.
- `default_disposition()` is ALWAYS `no_op`, even with actionable state: acting
  still requires an explicit, validated proposal. This guarantees a wake can
  produce no activity and no diary.

### 2. Diary is an internal inclination, not a duty (`core/life_engine/diary.py`)

- A writing intention must come from an internal source (experience,
  unresolved thought, memory, interest, affect, reflection desire). The bare
  schedule triggers `daily_time`, `schedule`, `session_end`, `report_request`
  are explicitly rejected.
- Four outcomes: `not_begin`, `draft`, `saved`, `discarded`. A saved entry must
  have content.
- Diary content is private and NEVER automatically converted to general
  memory (`converted_to_memory=False` always).
- `scheduled_wake_has_no_diary()` encodes the Stage D exit test: a timer wake
  alone never implies a diary; only an explicit internal intention can begin.
- The module holds decision logic only -- no storage, no CSD write, no privacy
  policy. Privacy/retention remain prerequisites for connecting real data.

### 3. Layering

Both are pure, provider-neutral modules exported from `core/life_engine`.
They do not mutate state, execute activities, or impose schedules. The
deliberator still owns the final choice.

### 4. Follow-up (same day): wake wired into LifeEngine

- `LifeEngine.consider_after_wake(origin, occurred_at)` was added WITHOUT
  changing the legacy `consider()` path (all 37 existing Life Engine tests still
  pass). It reads a snapshot, builds a `WakeOpportunity`, and:
  - if nothing actionable: returns `WakeConsideration(outcome="no_op",
    deliberated=False)` -- no deliberator call, no sink submission, no diary;
  - if actionable: delegates to the deliberator (which may still choose no-op),
    submits or records an error without retrying.
- Origin is traceable in the result; the no-op/diary guarantees are tested.
- One compatibility fix: LifeSnapshot MotivationSignal uses `active: bool`
  while raw CSD records use `status: "active"`; the wake gate now accepts both.
- Five integration tests pass. Full suite green (874 stable tests).

### 5. Diary privacy rules (done); storage intentionally deferred

- `core/life_engine/diary_privacy.py` implements the prerequisite privacy and
  retention rules: entries are private-by-default (explicit authorization to
  read), diary must never be routed to general memory / Life snapshots /
  proposal evidence / preference inference / goal origin / external actions,
  retention windows are caller-supplied (the module never picks a threshold),
  expiry only marks `eligible_for_erasure` (physical erasure is a later
  authorized step), and explicit delete-one/delete-all decisions are auditable.
- Eight tests pass. Full suite green (882 stable tests).

Diary logic and privacy rules now exist, but are NOT connected to a running
storage path. Persisting private diary content requires a separate, authorized
storage工程 (privacy data at rest); it must not be folded into Stage D casually.

### 6. Stage D exit condition reached

Stage D's four requirements: (1) wake separate from activity selection -- done;
(2) internally originated interests/goals -- already existed in life_engine
origin classification; (3) optional self-initiated writing with save/discard/
stop -- logic done, storage deferred; (4) scheduled wake can yield no activity
and no diary -- tested. The exit condition (choose activity or no-op from
persisted state with traceable origin) is met. Diary persistence is a separate
follow-up工程, not a blocker for Stage D.

## Consequences

Positive:
- Stage D's core semantics are captured and tested (12 tests) without touching
  the running engine or risking the 857-test baseline;
- the "no-op is always possible" guarantee is explicit and testable;
- the schedule-vs-inclination boundary for diary is enforced structurally.

Trade-offs:
- not reachable from a running system until wired into `LifeEngine`;
- diary has no storage/privacy layer yet, by design.

## Revisit conditions

Wire wake into `LifeEngine.consider()` and diary intention into activity
options only after privacy/retention rules exist for diary content. A future
ADR must cover any authority or storage change.
