# ADR 0013 — Stage C Core: Preference Reducer and Affect Snapshot

- Status: **accepted** (owner decision, 2026-12-02)
- Date: 2026-12-02
- Scope: Stage C (minimal living state) core logic — preference/self-model reducer and affect/drive snapshot
- Depends on: Stage C spec in `docs/architecture/individual-runtime-model.md`, `docs/design/cross-episode-evidence-and-preference-revision-contract.md`, `docs/design/motivation-signal-formation-and-lifecycle.md`
- Does not wire these into CSD authoritative storage (a larger, separate slice).

## Context

With the memory pipeline wired (ADR 0012), the project's own sequence
A→B2→B4→B3→B1→B→C→D→E→F→G puts Stage C next: a small self-model, current
affect/drive state, memory categories, and goal/commitment lifecycle. Motivation
and goals already exist as CSD mixins; the missing core pieces are a preference
reducer and an affect snapshot. The owner chose to follow the project order and
build these as tested, provider-neutral logic before touching CSD storage.

## Decision

### 1. Preference/self-model reducer (`core/csd/preference_state.py`)

- Versioned state with six transitions: `propose`, `strengthen`, `weaken`,
  `narrow`, `broaden`, `retire`. Every version keeps a `revision_of` link; all
  prior versions are preserved by the caller (append-only semantics).
- Guardrails from the design contract: a single ambiguous event cannot become
  a stable preference (confidence capped at 0.4 when tentative and <2 sources);
  counter-evidence accumulates and is never deleted to fake consistency; a
  direct correction from the person forces a confidence drop and cannot be
  averaged away or used to strengthen; owner/domain are never conflated
  (user_preference vs ai_interest).
- Pure computation: it never writes CSD, never accepts a proposal, and never
  owns authority. A future CSD-owned event will invoke it under authority.

### 2. Affect/drive snapshot (`core/csd/affect_state.py`)

- Motivation already carries `affect` as a signal kind. The snapshot groups
  accepted signals into affect (transient), drives (need/curiosity), and stable
  tendencies (interest/commitment), each retaining source evidence and version.
- The snapshot explicitly marks `affect_is_transient`: a passing mood must not
  be read as a durable preference (which is the reducer's job above).
- Unknown kinds are ignored, never silently reclassified. No universal decay
  timer is applied — each kind keeps its own lifetime semantics.

### 3. Evidence-sufficiency gate and goal terminal transitions (added same stage)

- `core/csd/evidence_sufficiency.py::judge_sufficiency()` implements Stage C's
  exit test that repeated observations must not automatically become
  preferences/goals: a single encounter (even several event ids in it, per
  XEP-06) is `tentative_only`; >=2 independent encounters with a direct
  statement is `propose_ok`; a direct correction is `correction_review` and is
  never averaged away; otherwise `insufficient`.
- `core/csd/goal_terminal.py` supplies the four goal transitions missing from
  goals.py per status.md: satisfied / abandoned / superseded / revision. Each
  produces a new version whose `revision_of` points at the previous version
  number; terminal states are final, superseded needs a successor, revision
  needs a changed statement/scope, and no transition starts an activity or
  grants a capability.

Both are pure, compute-only modules following the same boundary as 1 and 2.

### 4. Layering

Both are pure, read/compute-only modules in the core, with no CSD writes. This
matches the project's "build the deterministic积木 first, then wire under CSD
authority" rhythm used throughout the memory work.

## Consequences

Positive:
- Stage C's conceptual core now exists and is fully tested (18 tests) without
  risking the 837-test green baseline;
- the affect/stable distinction is explicit, preventing mood from leaking into
  identity;
- later CSD integration can call these functions under authority.

Trade-offs:
- neither module is reachable from a running system yet — they are logic only
  until a CSD-owned event/projection is added;
- the reducer assumes the caller preserves all versions; the storage layer
  must enforce that when wired.

## Revisit conditions

Reconsider transition rules when real cross-episode reviewer output exists, or
when CSD integration reveals a missing field. Any authority change needs a new
ADR.
