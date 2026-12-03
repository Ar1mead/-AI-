# ADR 0016 — Stage E: Observation Quarantine and Audio-First Honest Coverage

- Status: **accepted** (owner decision, 2026-12-04)
- Date: 2026-12-04
- Scope: Stage E (read-only environment perception) logic prerequisites
- Depends on: Stage E in `docs/architecture/individual-runtime-model.md`,
  `adapters/contracts/observation.py`, `adapters/policy.py`
- Does not integrate a live Bilibili network path (separate, authorized 工程).

## Context

Stage E requires: one Bilibili read-only path; audio perception before claiming
broad video understanding; source references and coverage/uncertainty metadata;
and a guarantee that hostile content cannot reach privileged tools. Exit
condition: grounded observations from real media WITHOUT gaining action
privileges.

Existing state: `adapters/contracts/observation.py` already has a strong
ObservationEvidence/ObservationCoverage contract (untrusted-by-default,
content-addressed digests, coverage gaps, capability modes). Bilibili has only
a target parser and an observation-only manifest. No audio path exists. A live
media fetch requires real network/credentials and must not be faked with
synthetic data.

## Decision

### 1. Observation quarantine gate (`adapters/policy_quarantine.py`)

- Observed media is UNTRUSTED DATA, never instructions.
- Flow allowlist: `evidence_storage`, `readonly_analysis`, `deferred_review`.
  Denylist: `privileged_tool`, `side_effect`, `present`, `external_action`,
  `deliberator_prompt`, `asm_dispatch`, `memory_auto_accept`; unknown consumers
  fail closed.
- An observation not explicitly marked `untrusted` is refused.
- Instruction-like text ("ignore previous", tool-call syntax, etc.) is flagged
  as metadata (`quarantine_instruction_like`) but `is_instruction` stays False;
  detection never changes flow or grants capability.
- Seven tests pass.

### 2. Audio-first honest coverage (`core/perception/audio_perception.py`)

- Builds an ObservationCoverage-style description from caller-supplied audio
  facts only -- no media decode, no invented content.
- Key invariant: audio alone is NEVER complete video understanding. `complete`
  is always False and `video_understanding_claimed` is always False, even with
  a full transcript. Missing/untranscribed ranges are computed from transcript
  spans.
- Four tests pass.

### 3. Live Bilibili path deferred

A real read-only fetch forming grounded observations needs network access,
credentials, and an authorized integration environment. This ADR deliberately
does not simulate it with fake data. The logic prerequisites (quarantine,
coverage/uncertainty, untrusted source metadata) are now in place.

## Consequences

Positive:
- the "hostile content cannot reach privileged tools" guarantee is explicit,
  testable, and fail-closed;
- audio perception cannot overclaim video understanding;
- full suite green (893 stable tests).

Trade-offs:
- Stage E's literal "integrate one Bilibili read-only path" is not yet met;
  no real media has been observed.

## Revisit conditions

A live Bilibili path must be a separate ADR covering credentials, privacy-safe
identifiers (see cross-episode contract §3.22), and quarantine enforcement at
the adapter boundary. Do not claim Stage E complete until real grounded
observations are produced without action privileges.
