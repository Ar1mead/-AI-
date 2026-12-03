# ADR 0017 — Stage F: ASM Governed Action Core (Decision Layer)

- Status: **accepted** (owner decision, 2026-12-04)
- Date: 2026-12-04
- Scope: Stage F (governed external actions) decision layer
- Depends on: Stage F in `individual-runtime-model.md`,
  `docs/design/autonomous-life-and-self-development.md` §4.5-4.6,
  `docs/design/claim-to-evidence-grounding.md`
- Does NOT execute real actions (separate, authorized integration 工程).

## Context

Stage F requires ASM integration with one low-impact action, validation of
dispatch/evidence/verification/retry/recovery, and the exit condition: external
actions are auditable and uncertain outcomes cannot trigger unsafe duplicate
execution. No ASM module existed -- only `requires_asm_governance` markers in
life_engine and design-doc principles (models/workers cannot self-escalate;
authorization, execution and verification live in ASM).

## Decision

`core/asm/governance.py` implements the pure DECISION layer:

1. **Authorization gates** — only low-impact actions (`notify_owner`,
   `record_private_artifact`) are in scope. Three explicit gates must pass:
   `quiet_hours_ok`, `frequency_ok`, `confirmation_ok`, plus a named
   `granted_by`. The module records an authorization decision from policy
   input; it never self-grants.
2. **Attempt lifecycle** — `authorized -> dispatched -> (verified | failed |
   cancelled | expired)`. A dispatched-but-unverified attempt may also be
   `mark_uncertain()` (timeout / no result). Each step carries audit refs
   (`dispatch_ref`, `verification_ref`, `evidence_refs`) and
   `build_audit_record()` exposes business-action / attempt / verification
   references.
3. **Core safety rule (`can_retry`)** — a `dispatched` or
   `verification_pending` (UNKNOWN outcome) attempt must NEVER be retried: the
   original action may have succeeded, so a retry could duplicate a real side
   effect. Only a DEFINITE `failed` opens a new attempt; `verified`,
   `cancelled`, `expired` are terminal.

Seven tests pass, including the explicit uncertain-outcome-no-retry case.
Full suite green (900 stable tests).

## Consequences

Positive:
- Stage F's central safety invariant is encoded as a simple, testable rule;
- every attempt is auditable by construction;
- no capability is granted by the decision layer itself.

Trade-offs:
- no tool dispatch, network, or side effect is implemented;
- "one integrated low-impact action" (exit condition's practical half) needs a
  real authorized environment.

## Revisit conditions

A real action integration must be a separate ADR covering: the concrete action,
credential handling, verification source, recovery semantics, and enforcement
that the executor calls `can_retry`/quarantine before any dispatch. Do not
claim Stage F complete until a real action has been dispatched, verified, and
audited without duplicate execution under uncertainty.
