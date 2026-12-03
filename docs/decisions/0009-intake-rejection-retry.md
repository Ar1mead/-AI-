# ADR 0009 — Rejected Intake: One Feedback-Driven Retry and Root-Cause Diagnosis

- Status: **accepted** (owner decision, 2026-12-02)
- Date: 2026-12-02
- Scope: what happens when CSD rejects a model's intake decision
- Depends on: ADR 0006 (intake-side semantics), ADR 0008, ADR 0003/0004
- Does not wire the runtime "conversation ended" call site (separate slice).

## Context

The owner asked: if the model's intake decision is wrong and CSD rejects it,
is the memory simply thrown away? Investigation showed:

- the **original observation** is never lost — it is already an append-only
  observation event;
- a rejected proposal is **not silently deleted** — it becomes a `rejected`
  proposal with a decision event recording the specific reason;
- but `evaluate_proposal` returns `already_decided` for a decided proposal, so
  the rejected attempt is terminal — no automatic recovery existed.

The owner then chose: retry ONCE with feedback (original content + the exact
rejection reason + related history given back to the model), and if it still
fails, diagnose *why it keeps being wrong* rather than just logging a string.

## Decision

### 1. Rejected is terminal for that proposal, but not the end of the attempt

A rejected proposal keeps its immutable record; it is never re-opened. A new
attempt produces a **new** proposal through the normal authority path. Nothing
is overwritten and the original observation remains intact.

### 2. One feedback-driven retry

- On rejection, re-ask the model with the **specific CSD rejection reason**
  included in the prompt, plus the same conversation content and related memory
  context.
- Default `max_retries = 1` (two total decisions). The owner explicitly chose a
  bound to prevent infinite loops and token burn.
- The retry provider is replaceable (`IntakeProvider.decide(..., feedback=...)`).
  Providers that ignore feedback still work; the rejection is preserved.

### 3. Structured root-cause diagnosis when retries are exhausted

- Every rejection reason is classified into a stable category: `quote_mismatch`,
  `missing_observation`, `wrong_evidence_type`, `locator_out_of_bounds`,
  `revision_target_missing`, `revision_digest_mismatch`, `inference_ref_error`,
  `format_error`, `unknown` (verbatim text retained).
- The outcome records attempts, all reasons, deduplicated root causes, and a
  final diagnostic string. This answers "why does it keep failing" with data
  (e.g. 8/10 failures are `quote_mismatch` → fix the prompt to demand exact
  quotes), rather than an inert log line.

### 4. Advisory boundary preserved

`intake_retry.py` never writes CSD state and never accepts memory. It only
re-asks the model and classifies failures. CSD re-validates every retried
proposal through the same authority path as the first attempt.

## Consequences

Positive:
- a single model mistake no longer wastes the whole conversation's memory value;
- repeated failures become diagnosable instead of opaque;
- no infinite retry loops; no weakening of CSD authority.

Trade-offs:
- one extra model call on rejection (bounded, acceptable);
- root-cause categories are matched against current reason strings — if the
  reason texts change, new ones fall into `unknown` and can be added there.

## Revisit conditions

Reconsider the retry bound or category set if observed failure patterns warrant
it. Any change to CSD authority semantics requires a separate ADR.
