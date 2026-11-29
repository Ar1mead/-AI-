# Host Identity Pseudonymization and Attested Observation — Stage 1A

**Status:** design/pre-implementation review only; no runtime behavior changed.  
**Date:** 2026-11-29 (UTC+08:00)  
**Repository:** `Ar1mead/QQBOT`  
**Target branch:** `feature/csd-cognitive-memory-slice`

## 1. Purpose and non-goals

Stage 1A creates a trusted host boundary between untrusted platform/worker observation DTOs and durable CSD observation events.

It must ensure that:
- raw platform account, actor, conversation and resource identifiers do not enter durable CSD event payloads, event IDs, source locators, diagnostics or model context through structured provenance fields;
- pseudonyms are deterministic within a pinned key version and purpose-separated;
- only the trusted host ingestion path can create the new host-attested observation event family;
- direct reads, duplicate acknowledgement and Recovery revalidate the attestation;
- all external observation content remains untrusted.

Stage 1A does **not** create canonical human/AI subjects, link QQ and Bilibili identities, accept preferences, change goals, grant platform action permissions, or make external content trustworthy. It does not promise anonymization of arbitrary personal information inside the observation's actual content text.

## 2. Verified current implementation gaps

The following are static findings against the runtime-code snapshot `870e049833f6f5ffad26e44547acea3326edb5f4` (the current branch HEAD later advanced through documentation-only commits):

1. `adapters/platforms/surfcore/mapping.py::map_surfcore_record` accepts platform references from the worker DTO and copies them into `ObservationEvidence`: `account_ref`, `external_ref`, `context_ref`, `actor_ref`, `parent_ref`, `source_ref`, and `source_artifact_ref`.
2. The same mapper derives `observation_id` as an ordinary SHA-256 over `platform\0account_ref\0record_id`. This is stable but not secret-keyed; low-entropy or guessable IDs can be dictionary-tested. Hashing is not pseudonymization.
3. `adapters/csd_mapping.py::observation_evidence_to_csd_event` copies these fields into a durable Observation v2 payload. The event ID is also derived from `adapter_id` and `observation_id`.
4. `source_ref` and `source_artifact_ref` are often URI-shaped locators containing the same raw platform identifiers. Protecting only `account_ref` would leave these leaks.
5. `WorkerHost` validates bounded worker responses but has no identity-key provider, pseudonymization stage, canonical subject resolver or CSD host-attestation writer. Its current worker result is an untrusted DTO.
6. `CognitiveMemoryStore.submit_event` accepts Observation v2 when its event ID/correlation/source strings match adapter provenance. Those strings are caller-controlled data, not proof of trusted host execution.
7. Observation v2 is a legacy durable contract. It must remain readable and immutable; historical v1/v2 events cannot be retroactively relabeled as host-attested or safely reinterpreted as canonical identities.

## 3. Threat model and trust boundaries

### Trusted components
- Host process configuration and its injected secret provider.
- A host-owned identity/pseudonymization service.
- A host-owned attestation signer.
- CSD's injected attestation verifier and append/recovery validation logic.
- The registered adapter manifest and the request metadata created by the host.

### Untrusted inputs
- SurfCore/adapter DTO fields, including any reference that merely looks opaque.
- Worker output, worker warnings and worker metadata.
- Platform content, comments, subtitles, messages and extracted text.
- Caller-supplied `event.source`, event IDs, correlation IDs and claimed host/adapter labels.

The worker must never receive identity key material, attestation secrets, a CSD connection, or the host's signing/verifying capability. It may temporarily handle raw platform references because it needs them to read the requested platform data; those values must remain inside the bounded worker/host ingestion exchange and must not be persisted or forwarded to the model.

This is an application trust boundary, not a defense against arbitrary code execution inside the trusted host process or an administrator with access to the host's secret store and database. Production worker isolation remains a separate requirement.

## 4. Host-only identity key contract

Introduce an injectable host-only provider, conceptually:

```python
class IdentityKeyProvider(Protocol):
    def active_key(self) -> IdentityKeyMaterial: ...
    def key_by_version(self, key_id: str, version: int) -> IdentityKeyMaterial: ...
    def pseudonymize(self, purpose: str, platform: str, raw_ref: str) -> str: ...
    def sign_observation(self, canonical_envelope: bytes) -> HostAttestation: ...
    def verify_observation(self, canonical_envelope: bytes, attestation: HostAttestation) -> bool: ...
```

This is an interface sketch, not an instruction to expose key bytes through the protocol. Prefer narrow signing/pseudonymization operations; the raw secret should remain encapsulated by the provider.

Requirements:
- Explicit non-secret `key_id` and positive `key_version`; the selected version is written into the attested event metadata.
- Missing key, unknown version, unavailable secret store, malformed key material or failed verification must fail closed. Never silently generate a replacement key on startup.
- Key material must not appear in Git, CSD payloads, logs, worker requests, exception messages, model prompts or test fixtures committed to the repository.
- Stable pseudonyms require the same key version across restarts. Stage 1A must pin one active identity-key version and must not silently rotate it. Rotation/alias migration is a later explicit operation; a key-version change without migration would split the same platform identity into unrelated pseudonyms.
- Retain every historical attestation-verification key version for as long as any durable event references it. Deleting an old attestation key would make direct reads/Recovery of valid historical events impossible. Back up and restore the key-version set as part of the CSD recovery plan; do not treat key rotation as deleting old keys. The identity pseudonymization key and attestation key are separately domain-derived, but their version lifecycle must be recorded explicitly.
- The secret provider must be injectable for tests. Production key custody/backup/restore must be selected and verified before production deployment; an in-memory test provider is not a production key store.

### Canonical, purpose-separated HMAC input

Use HMAC-SHA-256, not plain SHA-256. Construct an unambiguous, length-prefixed byte encoding with a fixed protocol label, purpose, platform, and exact UTF-8 reference bytes. Do not concatenate variable-length values with an unescaped delimiter.

Conceptual fields:
- protocol: `qqbot.csd.identity-ref.v1`
- purpose: one of `account`, `conversation`, `actor`, `resource`, `parent`, `source_locator`, `source_artifact`, `observation`
- platform: normalized allowlisted platform identifier (`qq` or `bilibili`)
- raw reference: exact UTF-8 bytes supplied by the platform adapter

Do not Unicode-normalize opaque platform IDs: normalization can merge distinct platform identifiers. Reject invalid UTF-8/control characters and enforce length bounds before HMAC. The output should be a versioned opaque reference such as `idref:v1:<key-id>:<purpose>:<lowercase-hex>`; it must not include any raw or reversible component.

The same raw string used as an actor ID and a resource ID must produce different outputs. The same ID on QQ and Bilibili must produce different outputs. The same input under a different key version must produce a different output.

## 5. Exact field transformation inventory

Before CSD append, the trusted host must transform every structured reference field, not only account identity:

| Observation v2 source field | Stage 1A treatment |
|---|---|
| `account_ref` | HMAC purpose `account` |
| `context_ref` | HMAC purpose `conversation` for QQ; purpose `resource` for Bilibili video context |
| `actor_ref` | HMAC purpose `actor` |
| `external_ref` | HMAC purpose `resource` |
| `parent_ref` | HMAC purpose `parent` |
| `source_ref` | HMAC purpose `source_locator`; never persist raw URI |
| `source_artifact_ref` | HMAC purpose `source_artifact`; never persist raw URI |
| `observation_id` | replace the worker's unkeyed derived ID with a host-keyed purpose `observation` pseudonym before forming the CSD event ID |

Keep non-identifying semantics such as `platform`, `context_kind`, `actor_role`, `observation_kind`, `content_language`, `source_sequence` and `historical` only where the current schema requires them and validation remains strict.

The current `observation_id` is derived from a plain SHA-256 of platform/account/record ID. Treat it as a potentially guessable stable identifier even though it is not the raw ID. HMAC the complete worker-produced identifier at the host boundary before persistence; do not assume that the unkeyed hash is safe because it is one-way.

`content_digest` is a digest of the actual content bytes, not an identity reference. Keep it for content-integrity checking, but do not claim it anonymizes content. The content itself and free-form coverage notes may contain personal information or identifiers; Stage 1A must preserve the evidence text as untrusted content and must not describe it as sanitized. Coverage notes should be constrained to bounded adapter-controlled notes/codes and must not echo raw identifiers.

## 6. New host-attested observation event family

Add a new versioned event family (proposed name: `experience.observation_recorded.v3`). Do not change the semantics or validation of legacy v1/v2 events.

The new payload should include:
- the same observation semantics and coverage contract needed by downstream evidence readers;
- only host-pseudonymized structured references;
- an identity metadata block with scheme, key ID and key version;
- an attestation block with algorithm, attestation key ID/version and MAC/signature.

The host attestation must bind a canonical envelope containing at least:
- event ID, occurred-at, correlation ID, event type and host-selected source;
- registered adapter ID/version and platform;
- request ID or host ingestion nonce;
- the complete canonical payload excluding only the attestation MAC/signature field itself.

Use a separate, domain-derived attestation key from the identity pseudonymization domain. The attestation is proof that the trusted host ingestion path created this event; it is **not** proof that the platform content is true, that the actor is a real-world person, or that two platform accounts belong to the same person.

### Append boundary

- Public `CognitiveMemoryStore.submit_event` must reject the v3 host-attested event family unconditionally, even if the caller copies the expected `source`, event ID prefix, key metadata or adapter labels.
- Add a narrow host-only append path/facade. It must validate the host attestation before append and use the same event-local validator used by direct reads, duplicate acknowledgement and Recovery.
- The verifier must be injected into CSD as a narrow verification capability; CSD must not receive or persist raw secret key bytes.
- The host signer must bind the registered adapter manifest and host-created request context. Do not treat adapter ID/version or source strings returned by the worker as authoritative.
- Direct event reads, idempotent duplicate handling and Recovery must re-verify the attestation. A digest-consistent event inserted/modified directly in SQLite without a valid host attestation must fail closed.
- A caller-provided `source` string is never an attestation. Do not reuse the legacy `internal=True` boolean as the only trust proof for v3.

Python private methods/capability objects are defense-in-depth within one process, not a security boundary against arbitrary in-process code execution. The MAC verification during Recovery is required so a direct SQLite write cannot become trusted merely by copying a source string and recomputing ordinary event digests.

## 7. Host ingestion sequence

1. Host creates a request and binds it to a registered adapter manifest.
2. Worker receives only the request fields and raw references required for platform read access; no identity/attestation keys or CSD handles are provided.
3. Host validates worker response size, protocol version, manifest/platform match, request target match, evidence schema and metadata bounds.
4. Host pseudonymizes every structured reference, including the derived observation ID and URI-shaped locators. Raw values are not copied into logs, warnings, error details or model context.
5. Host creates the v3 event envelope and signs its canonical form using the separate host-attestation domain.
6. CSD verifies the attestation and event schema inside the append transaction, then stores the immutable event.
7. Direct reads and Recovery repeat the same attestation verification before treating the event as a valid observation/evidence source.

No model call occurs before step 4. No pending proposal, memory acceptance, preference update, goal change, Life Engine ranking or external side effect is part of this slice.

## 8. Required adversarial test matrix

### Pseudonymization
- Same key/version/purpose/platform/raw value is deterministic across provider instances/restarts using the same fixture key.
- Same raw value under account vs actor vs resource vs source-locator purposes produces distinct pseudonyms.
- Same raw value on QQ vs Bilibili produces distinct pseudonyms.
- Different key versions produce different pseudonyms; unknown or unavailable versions fail closed. A previously used attestation key version remains available for historical direct-read/Recovery verification.
- Ambiguous delimiter/control/oversized/invalid input encodings are rejected; length-prefix encoding has no collision pairs.
- Raw account, actor, conversation, resource, parent and URI references do not appear in serialized CSD payload, event ID, correlation ID, source, logs or diagnostics.
- The worker's plain-SHA256 observation ID is transformed before persistence; a dictionary-test fixture demonstrates that the durable value is not the unkeyed hash.
- Free-form content is preserved and explicitly remains untrusted; tests must not falsely assert that personal information inside content has been removed.

### Host attestation and CSD
- Public submit rejects v3 even when source/event IDs/key labels are forged to look valid.
- A valid host-created v3 event appends; invalid MAC, wrong key ID/version, changed payload, changed event envelope, wrong manifest or wrong request nonce fails closed.
- Direct reads and duplicate delivery reject a digest-consistent event with a missing/invalid attestation.
- Recovery rejects a direct-SQL forged v3 event with recomputed ordinary payload/envelope digests but no valid host MAC.
- Legacy v1/v2 events remain readable and recoverable exactly as before and remain explicitly unbound.
- Valid duplicate delivery remains idempotent; same event ID with changed pseudonymized content conflicts.
- The worker never receives key bytes, signer/verifier objects, or a CSD connection.

### CI scope
Every new standalone test file must be added to both push and pull-request path filters in `.github/workflows/csd-cognitive-slice.yml`. Keep focused tests in the full Ubuntu/Windows matrix. Do not claim a test passed until a hosted run on the corresponding code SHA completes.

## 9. Stage 1A exit criteria

Stage 1A is complete only when:
1. all structured platform references and derived observation identifiers are pseudonymized before durable storage;
2. host attestation is cryptographically bound to the complete canonical event envelope;
3. public submit cannot forge the new event family;
4. direct reads, duplicates and Recovery all verify attestation;
5. legacy history remains unchanged and explicitly unbound;
6. all adversarial tests pass on hosted Ubuntu and Windows;
7. the production secret-provider and backup/restore decision is documented without committing secrets.

**Current status:** none of the Stage 1A runtime changes or tests in this document have been implemented. This document is a design contract only.


## 10. Integration checklist from current CSD event history

The new event family must be wired consistently through every current observation-family decision point in `core/csd/cognitive.py`. Static search at the reviewed HEAD found these exact existing v1/v2 branches/allowlists:

- event-family registration in `_validate_event` (around line 510);
- accepted evidence-family checks in `_validate_existing_evidence_history` (around line 575);
- decision evidence-family check (around line 738);
- event-local validation for direct reads, duplicate acknowledgement and Recovery (around lines 1092–1094);
- grounded proposal evidence-family validation (around lines 1550–1554);
- projection application dispatch (around lines 1714–1717);
- decision evidence-family validation (around line 1926);
- candidate evaluation evidence-family validation (around line 2268);
- Recovery's known-event-family allowlist (around line 3033).

Do not merely add the v3 constant and append method. Every evidence-type allowlist must make an explicit decision to accept v3 as an observation while preserving the stricter v3 attestation validator. Any path that currently calls the v2 validator directly must dispatch to the appropriate version-specific validator.

### Existing test and CI entry points
- Existing adapter mapping tests: `tests/test_surfcore_observation_mapping.py`.
- Existing worker host tests: `tests/test_adapter_worker_host.py`.
- Existing CSD observation-v2 integration tests: `tests/test_csd_observation_v2.py`.
- Existing workflow `.github/workflows/csd-cognitive-slice.yml` explicitly path-filters these tests for both push and pull_request and also runs full test discovery. If a new dedicated file such as `tests/test_csd_host_attested_observation.py` is created, add it to both path-filter lists and ensure it is included in the executed discovery/full suite. A test file that is not path-filtered can change without triggering this workflow.

## 11. Future locator retrieval and reversibility

HMAC pseudonyms are intentionally irreversible. After Stage 1A, CSD alone cannot reconstruct a raw QQ message ID, Bilibili video ID, account ID or source URI from the pseudonym.

This is the correct default for the cognitive event log, but it has a future integration consequence: any later authorized platform operation that must revisit or act on a specific external resource cannot reverse the CSD pseudonym. Such a capability would require a separate host-only encrypted locator vault (or a fresh platform discovery step), with:
- encryption keys separate from identity pseudonymization and event-attestation keys;
- explicit access policy and audit events;
- no worker or model access to the vault by default;
- no raw locator copied back into CSD events or ordinary logs;
- recovery/backup and key-rotation design before production use.

Do not add this vault in Stage 1A. Stage 1A remains read-only and one-way. This note prevents a later implementation from weakening the CSD privacy boundary just to make outbound actions convenient.


## 12. Pre-implementation security review clarifications — 2026-11-29

The following requirements close ambiguities found by reviewing the actual request, worker and mapping contracts. They refine this design; they do not authorize runtime changes before the CI capacity gate.

### 12.1 Host-created request identity and replay

- Do not treat `ObservationRequest.request_id` as proof of host origin. It is supplied at the adapter API boundary and may be caller-controlled. The host ingestion service must create its own cryptographically random request nonce (at least 128 bits from the OS CSPRNG) after selecting the registered adapter manifest.
- Keep the caller request ID, host nonce, adapter ID/version, platform and normalized target binding as distinct values. Only the host nonce and host-selected manifest identity are included in the attested envelope. Do not copy a caller-provided ID into a field described as host-authenticated.
- A retry of the exact same signed event/envelope is an idempotent duplicate. A new ingestion attempt must get a fresh host nonce and a fresh event identity. The append transaction must reject reuse of one host nonce by a different event identity; enforce this with a durable uniqueness check/index, not a process-local set. Recovery must validate this invariant too.
- The attestation binds the nonce, but the nonce is not a substitute for the MAC. Never accept a worker-provided nonce or request binding.

### 12.2 Pre-ingestion data-flow and diagnostics

- The privacy boundary starts before model context, durable storage and diagnostics—not merely at CSD serialization. Raw `ObservationRequest.target_ref`, request payload fields, worker DTO references and URI locators may be used transiently for the requested platform read, but must not be added to model prompts, durable request logs, event metadata, error messages, telemetry or ordinary diagnostics.
- Treat worker warnings and free-form error details as untrusted content that may echo identifiers. Do not persist or forward them verbatim. Map recognized failures to a small allowlisted error-code vocabulary and discard unknown free-form details; any retained bounded semantic note must be host-authored and demonstrably identifier-free.
- The host must construct the v3 payload from an explicit allowlist of schema fields after transformation. Do not serialize arbitrary worker metadata or copy unknown keys into provenance.
- Validate structured references before HMAC: exact UTF-8 encodability, bounded byte length per field, reject NUL and disallowed control characters, reject empty/whitespace-only values, and avoid logging rejected values. Do not Unicode-normalize opaque IDs. Define separate maximum byte limits for account/actor/resource refs and URI locators in the implementation contract; do not rely on a single unconstrained string validator.
- This does not claim that arbitrary observation content, captions, messages, subtitles or extracted text is scrubbed. Such content remains untrusted and must not be described as anonymized. Keep it out of model context until the later trust/ingestion policy explicitly permits it.

### 12.3 Key hierarchy and version lifecycle

- Replace the single ambiguous provider sketch with two narrow capabilities: an identity pseudonymization service and an event-attestation signer/verifier. Neither API exposes raw key bytes to WorkerHost, adapters or CSD.
- Specify deterministic domain-separated key derivation from a host master secret using HMAC-SHA-256 with fixed, versioned labels (for example, separate labels for identity references and event attestation). Identity purpose separation remains an additional input domain. The identity and attestation derived keys must never be interchangeable.
- Record independent non-secret key IDs and positive versions for the identity and attestation domains. Pin active versions in host configuration; missing or mismatched configuration fails closed. Verification resolves the exact historical attestation key ID/version recorded in the event. Do not silently fall back to the current key.
- Document a production secret-provider decision, backup/restore procedure and key availability check before deployment. Backups must preserve all versions required by durable events. Loss of an identity key prevents stable future pseudonym generation; loss of an attestation key prevents historical verification. These are separate operational failure modes.
- Use constant-time MAC comparison. Reject malformed algorithm labels, key IDs, versions, MAC lengths and encodings before comparison. MAC is over a canonical, versioned envelope encoding with deterministic field ordering and explicit UTF-8/JSON constraints; reject non-finite numbers and unsupported payload types rather than silently coercing them.

### 12.4 Attested payload and URI policy

- The host must never persist a raw source URI after HMAC transformation. Do not assume parsing a URL and replacing only its final path segment is sufficient: identifiers may occur in hostnames, query strings, fragments, nested/escaped paths and user-info. Treat the complete original locator as an opaque value for its dedicated HMAC purpose.
- The host-created event ID and correlation ID must be derived only from host-selected non-secret metadata and host pseudonyms; they must not embed adapter-supplied raw references, caller request IDs or unkeyed worker observation IDs.
- Include an explicit attestation envelope version and canonicalization version. Bind event ID, occurred-at, correlation ID, event type, host-selected source, registered manifest identity/version, platform, host nonce, identity key ID/version, and the complete canonical payload excluding only the MAC bytes. Attestation algorithm and key metadata are themselves validated and bound.
- The v3 schema validator must reject raw/unversioned references in every structured reference slot and require the correct purpose/platform/key-version prefix. Prefix checking is schema hygiene only; cryptographic attestation remains mandatory.

### 12.5 Scope and compatibility clarifications

- Existing adapter DTOs and `ObservationEvidence` remain untrusted transport structures. Do not mutate their meaning globally or pretend their current fields have become pseudonymous. Introduce a separate host-ingested v3 type/constructor so legacy v2 mapping remains stable and clearly marked as un-attested.
- Ensure the host's registered manifest is the source of adapter ID/version/platform; do not trust metadata returned by the worker even if it matches expected strings. Confirm the requested operation/capability is declared by the manifest before dispatch.
- The host should discard or redact transient raw DTO references as soon as v3 construction completes, but Python object deletion is not secure memory erasure and must not be represented as such.
- No arbitrary-content sanitization, locator vault, account linking, subject resolution, preference changes, goal changes, or outbound platform action is introduced by these clarifications.

**Implementation readiness note:** Stage 1A is still design-only. Before coding, turn the limits, envelope canonicalization, key derivation labels, nonce uniqueness storage and host-only capability construction into explicit typed contracts and focused tests. Do not relax the CI/billing gate recorded in the current handoff.


## 13. CSD event-store integration review — 2026-11-29

A second static pass followed the actual append, duplicate, direct-read and Recovery control flow in `core/csd/cognitive.py`. The following wiring details are mandatory; the section 10 checklist remains the exhaustive event-family inventory.

### 13.1 Keep public validation and host authority separate

- Current `submit_event()` calls `_validate_event(event)` and then `_append_event(..., internal=False)`. Do not make v3 public by adding it to the generic public event allowlist or by trusting the existing `internal` boolean.
- Add an explicit host-ingestion capability/facade whose construction is controlled by the trusted host composition root. Its append method must accept only a host-created, already-pseudonymized and attested envelope and must invoke the injected verifier inside the same CSD write transaction before insertion.
- Prefer a dedicated capability type/token that is not passed to adapters or workers. The capability object is in-process defense-in-depth, not a sandbox against hostile code executing inside the host interpreter. The MAC remains the durable trust proof.
- The CSD store must receive a narrow verifier interface at construction. It must not receive signer methods or key bytes. The host signer should not be reachable from the worker-facing adapter interface.
- The generic event validator must continue to reject v3 through public submission. A distinct internal validation branch may validate schema, but must require an explicit verified-host context/capability; a boolean such as `internal=True` alone must never authorize v3.

### 13.2 One event-local attestation verifier across all trust paths

- Current `_validate_event_local_shape` is called by `get_event` and duplicate acknowledgement. Recovery separately iterates the immutable stream, validates canonical event JSON with `_validate_event`, then rebuilds projections. These are distinct code paths.
- Extract one version-specific v3 validator that checks schema, pseudonym reference format/purpose/platform/key version, canonical envelope and attestation. Call it from: host append transaction; `_validate_event_local_shape` for direct reads and duplicate acknowledgement; and Recovery's per-event validation loop.
- Recovery must not infer trust from `source`, event ID, an `internal` flag reconstructed from durable strings, or ordinary SHA-256 payload/event digests. Those digests detect accidental inconsistency; only the injected MAC verifier establishes host origin.
- Existing proposal/evidence readers call `get_event` for referenced observations. Once v3 is accepted as an evidence family, ensure those paths therefore reach the same attestation verifier rather than validating only the event-type string.
- Keep event-family allowlists, projection dispatch and evidence validators version-aware. Avoid broad replacement of v2 validator calls with a permissive union validator.

### 13.3 Durable nonce uniqueness and transaction ordering

- The append transaction should validate the incoming candidate's canonical schema and MAC before either insertion or duplicate acknowledgement. For an existing event ID, validate the stored event's MAC first, then compare immutable envelope/payload for exact idempotency.
- For a new event ID, check the host nonce against prior v3 events inside the same `BEGIN IMMEDIATE` transaction (or a dedicated table with a unique constraint in the same transaction). Reject reuse for a different event. Exact same event ID + exact same attested envelope is the only allowed retry.
- Recovery must rebuild/check the nonce uniqueness invariant over the authoritative event stream, not trust a derived projection or process-local cache. If a dedicated nonce ledger is introduced, it must be rebuildable from signed event history and consistency-checked.
- Do not rely on a process-local "seen nonce" set: multiple host processes/restarts and concurrent append attempts must remain safe.

### 13.4 Projection and migration compatibility

- Schema migration must be additive and transactional. Existing database schema v6 and v1/v2 event history remain valid; no migration may rewrite old event payloads, event IDs, source strings or digests to make them look attested.
- Projection rebuild must treat v3 as an observation only after MAC validation, and must not invoke signer, adapter, model, network or platform code. Recovery uses verifier-only capability and the historical key resolver.
- Direct reads of v3 must fail closed if the verifier or historical key is unavailable. Legacy v1/v2 direct reads must retain their existing behavior and must be explicitly classified as legacy/unattested, not upgraded by inference.

**Static review result:** the existing code has a clean central append transaction and a shared local-shape path for reads/duplicates, but Recovery has a separate validation loop. The implementation must explicitly wire the same v3 verifier into all three locations. No source code or tests were changed in this review.


## 14. Observation-family consumer audit — 2026-11-29

A full occurrence scan of `OBSERVATION_EVENT` / `OBSERVATION_EVENT_V2` in `core/csd/cognitive.py` found an additional pre-existing validator-dispatch defect relevant to the Stage 1A migration.

### 14.1 Confirmed v2 dispatch inconsistency

In the ordinary (non-grounded) proposal decision path, the code first permits both v1 and v2 observation event types, but then unconditionally calls the v1-only `_validate_observation(evidence_record["payload"])`. That v1 validator requires an exact six-field payload and rejects the provenance-complete v2 payload. This is inconsistent with the event-type allowlist and the v2 support elsewhere.

This appears to be a latent decision-path defect, not a Stage 1A regression. It must be fixed with a focused regression test before or alongside v3 integration:
- create a valid v2 observation;
- create an ordinary proposal referencing that observation;
- run the deterministic decision path;
- verify the v2 evidence is validated by the v2 validator and the expected decision is recorded;
- retain a negative test for unsupported event families.

Do not simply loosen the v1 validator to accept v2 fields. Keep strict version-specific validation.

### 14.2 Use one version-aware observation evidence dispatcher

Stage 1A should introduce one internal helper conceptually equivalent to `validate_observation_evidence_event(event, verification_context)`, with explicit branches:
- v1: legacy shape validator; classify as legacy/unattested;
- v2: legacy provenance validator; classify as legacy/unattested;
- v3: strict schema + pseudonym-purpose/key-version checks + host MAC verification; classify as host-attested.

Use the dispatcher consistently wherever code consumes an observation as evidence, not merely in the event-type allowlists. At minimum audit:
- existing evidence-history validation (currently checks v1/v2 then calls `get_event`);
- decision evidence-history validation and ordinary proposal evaluation;
- grounded claim evaluation;
- candidate evaluation and all evidence projection/replay consumers;
- direct event reads, duplicate acknowledgement and Recovery;
- projection application and Recovery's known-event-family allowlist.

For each consumer, distinguish "is an observation event" from "is a cryptographically verified observation event". An event-type match alone must never authorize evidence use. The helper must preserve v1/v2 compatibility while ensuring v3 always passes the attestation verifier.

### 14.3 Acceptance criteria added

- Add a v2 ordinary-proposal regression test proving the current inconsistent dispatch is corrected.
- Add v3 evidence tests across both ordinary and grounded proposal paths; no unverified v3 observation may be used to accept a memory candidate.
- Add tests that v1/v2 remain readable and explicitly legacy/unattested, while v3 missing verifier/key fails closed.
- Add a static or focused test ensuring every evidence consumer uses the version-aware dispatcher rather than hand-written v1/v2 type checks followed by a single-version validator.

No source or test was changed in this audit. This is a code finding and test requirement only; do not claim the regression is fixed until implemented and executed.


## 15. Exact observation-consumer wiring checklist — 2026-11-29

A follow-up scan traced the concrete consumers in `core/csd/cognitive.py` and `core/csd/cross_episode_review.py`. Do not implement v3 by globally adding its constant to every `{v1, v2}` set. Each site has a distinct responsibility.

| Code location / current behavior | Required v3 treatment |
|---|---|
| `_validate_event` event-family allowlist and v2 dispatch (around lines 510–527) | Keep public v3 rejection. Add a separate host-authorized v3 schema branch; never authorize by `internal=True` alone. |
| `_validate_existing_evidence_history` (around 552–576) | Preserve backward-sequence check; dispatch existing observation through `get_event`/the common version-aware verifier, including v3. |
| `_validate_decision_event_history` (around 713–739) | Current evidence loop checks type and chronology using SQL rows but does not load/verify observation events. For any accepted/accepting outcome, resolve each extant observation through the common verifier; keep missing evidence semantics unchanged. |
| `_apply_decision` (around 1907–1926) | Same gap in the decision-local validator: SQL type check alone is insufficient for v3. Verify the actual historical event and enforce chronology before an accepted decision is considered valid. |
| `_evaluate_grounded_claims` (around 1545–1557) | Current `get_event` read is a useful integrity boundary; replace hand-written v1/v2 shape branch with the common dispatcher. v3 content remains untrusted and only becomes admissible as source evidence after attestation verification. |
| `evaluate_proposal` ordinary path (around 2261–2272) | Fix the confirmed bug: it permits v1/v2 event types but always invokes v1 validator. Dispatch v1 and v2 correctly; add v2 ordinary proposal regression. Add v3 only through the common verifier. |
| `_apply_projection_event` (around 1714–1718) | Projection replay may accept v3 only after Recovery has verified its attestation; still validate the v3 schema here as defense-in-depth, without signer/network/model calls. |
| `recover` known-event allowlist and replay loop (around 3000–3033) | Add v3 family and invoke the same MAC verifier for every v3 event before projection. Rebuild and validate host nonce uniqueness from durable history. |
| `cross_episode_review._resolve_reference_bundle` (around 219–249) | `store.get_event` already provides the direct-read integrity boundary; expand the observation family only alongside common verification. Add an explicit v3 provenance projection allowlist that cannot accidentally expose identity pseudonyms or raw locator fields to the reviewer/model. |
| `cross_episode_review._build_review_snapshot` (around 498+) | Proposal event read remains normal CSD integrity path. Ensure source observations have been verified by the resolver; snapshot provenance for v3 must contain only host-approved non-identifying metadata, not HMAC refs or raw locators. |

### 15.1 Important distinction: event existence vs trusted evidence

- Chronology and event-family membership are necessary but not sufficient.
- Every observation used to support an accepted memory/decision must pass version-aware event validation. For v3, this includes MAC verification using the event's historical key version.
- Missing evidence may retain the current `needs_more_evidence` / rejected behavior; a present but invalid or unverifiable v3 event is corruption/untrusted input and must fail closed, not be silently downgraded to missing evidence.
- Rejected decisions may record why evidence was disallowed, but they must not use invalid v3 content to support any accepted state.
- Keep legacy v1/v2 readable and classified as legacy/unattested. Their compatibility must not be misrepresented as cryptographic host attestation.

### 15.2 Test placement and required cases

- `tests/test_csd_observation_v2.py`: add the missing ordinary proposal -> v2 evidence -> `evaluate_proposal` regression next to the existing grounded v2 test. Existing test coverage confirms grounded v2 use, not ordinary v2 decision use.
- `tests/test_csd_cognitive.py`: add accepted decision-history tampering/forgery tests proving SQL event-type membership alone cannot authorize v3; ensure chronology and verifier are both enforced.
- Add focused v3 suite (new `tests/test_csd_observation_v3.py` or equivalent) for public-submit rejection, host append, direct read, duplicate, Recovery, nonce reuse, key rotation/historical key resolution, and invalid/tampered MAC.
- `tests/test_csd_cross_episode_review.py`: add v3 source evidence review coverage, including that reviewer snapshots never contain account/context/actor/parent pseudonyms or source URI locator pseudonyms.
- Run a static audit/test asserting all observation evidence consumers route through the shared dispatcher. This should fail when a future consumer adds a v3 event-type check but omits attestation verification.

No runtime code or tests were changed in this audit. These are implementation requirements, not passing test results.


## 16. Existing DTO/worker bounds audit — 2026-11-29

A static read of `adapters/contracts/observation.py`, `adapters/worker_protocol.py`, `adapters/worker_host.py`, `adapters/csd_mapping.py`, and `adapters/platforms/surfcore/mapping.py` identified the current bounds and several pass-through boundaries. This section records existing behavior; it does not adopt these values as the v3 contract.

### 16.1 Existing limits (not v3 identity-reference limits)

- Worker protocol v4 caps a complete JSON message at 1 MiB and request input bytes at 512 KiB.
- Request/response IDs and adapter labels use a default maximum of 128 **characters**; target references use 512 characters; modality strings use 64 characters; modality count is at most 16.
- A worker response carries at most 128 evidence items and 64 warnings; each warning is bounded to 1,024 characters; error_code is bounded to 128 characters.
- Result metadata allows at most 16 scalar entries; keys are at most 64 characters; string values are at most 1,024 characters; integer values use signed 64-bit bounds.
- SurfCore mapping caps normalized content at 256,000 characters and a QQ batch at 500 records.
- These are existing transport/mapping limits, generally expressed in characters for strings. They are **not** UTF-8 byte limits for account/actor/resource/URI references and must not be reused as the v3 pseudonymization contract. The v3 contract still needs separately justified per-purpose byte bounds, exact UTF-8 validation, and explicit event-envelope/content/coverage limits. Do not invent those values.

### 16.2 Current pass-through risks to close at the v3 host boundary

- `response_to_observation_result()` copies `WorkerResponse.warnings` into `ObservationResult.warnings` unchanged. The protocol only bounds their count/length; it does not prove that warning text is free of account IDs, URI locators, request refs or echoed worker input.
- `WorkerHost.observe_with_metadata()` returns `response.result_metadata` through `WorkerHostResult` unchanged. Scalar type/size validation is not a privacy allowlist.
- `ObservationCoverage.notes` are free-form non-empty strings; they are not a safe metadata vocabulary merely because the containing JSON message is bounded.
- Current `ObservationEvidence` validates reference strings as non-empty but does not impose per-field maximum lengths or reject all control characters. The worker protocol bounds some transport identifiers, but not every evidence reference field by purpose.
- Current `WorkerHost` binds response request_id and adapter identity/version to the request, then checks evidence platform/target. This is transport correlation, not host attestation. The request_id is caller-originated and must never be treated as the v3 host nonce or proof.
- The worker must receive raw target/resource references transiently when required to perform a platform read. That does not authorize copying them to model context, durable event metadata, logs, telemetry, diagnostics or free-form errors.

### 16.3 Required typed-contract and test follow-up

- Define separate v3 types for raw host-ingestion input, pseudonymized observation payload and signed attestation envelope. Keep legacy `ObservationRequest`, `ObservationEvidence`, and worker protocol v4 semantics unchanged.
- For each structured reference field, record the maximum in UTF-8 bytes (not Python character count), purpose, platform applicability, validation owner, transformation timing, and whether the field may appear in CSD or reviewer context. Select limits only after examining upstream platform/worker constraints and host configuration.
- Replace free-form worker warning/error forwarding on the v3 ingestion path with host-authored allowlisted codes; do not retain unknown worker strings. Result metadata and coverage notes must either be excluded from the v3 durable/reviewer projection or mapped through an explicit host-approved schema.
- Add tests with distinctive raw sentinel strings in request IDs, target refs, evidence refs, warnings, error details, result metadata and coverage notes. Assert that none appear in v3 event envelope/payload, reviewer input, logs, telemetry or diagnostics; assert that the expected host-authored error code remains.
- These findings are static. No runtime or test changes were made, and no test was run.


## 17. Cross-episode reviewer snapshot: transitive identifier leak and v3 projection contract

### 17.1 Confirmed transitive identifier path

Static tracing found that the v2 event identifier is not an independent harmless label:

- `adapters/platforms/surfcore/mapping.py::map_surfcore_record` derives `observation_id` as SHA-256 over `platform\0account_ref\0record_id`.
- `adapters/csd_mapping.py::observation_evidence_to_csd_event` forms the durable event ID as `observation:{adapter_id}:{observation_id}`.
- `core/csd/cross_episode_review.py::_source_evidence` currently includes the source `event_id` in each source record and includes `evidence_event_id` in each evidence span.
- The review snapshot also passes the original nested historical `claim` object, which contains evidence-span event IDs, plus `proposal_id`, `proposal_event_id`, `claim_id`, and deterministic `claim_digest` fields. The source record additionally carries `event_type`, `sequence`, `occurred_at`, and `source`.

Therefore removing `account_ref`, `context_ref`, `actor_ref`, and `parent_ref` from the top-level observation payload is insufficient. A derived `observation_id`, CSD event ID, correlation ID, claim evidence reference, or digest may remain a stable/linkable surrogate. The v3 reviewer boundary must be tested transitively over the complete serialized provider input, including nested claims and evidence spans.

### 17.2 Separate v3 review projection; preserve v2 snapshots

Do not change the existing v2 review-input contract or rebuild old v2 review digests with a new shape. When v3 source observations are present, build a separate explicit v3 projection with a distinct review contract version. Do not pass the v3 event or payload mapping directly into the existing v2 `_source_evidence` provenance tuple.

The v3 provider input should use only review-local aliases and allowlisted semantics:

- Assign each source a deterministic-within-this-snapshot alias such as `source-01`, ordered by historical sequence. The alias is scoped to one review snapshot only; it is not persisted, derived from a CSD/event ID, or reused across reviews.
- Rewrite every claim evidence reference to the corresponding review-local source alias. Do not include original event IDs in `source_evidence`, evidence spans, nested claims, support/counter references, or diagnostics.
- Construct claims from an explicit field allowlist (claim text plus quoted text and validated Unicode-codepoint start/end offsets). Do not pass the original claim mapping wholesale. Omit internal memory/proposal/decision/event IDs, claim IDs, source-event ID arrays, and stable claim digests from provider context unless a later reviewed requirement proves one is essential; if needed, replace it with a snapshot-local alias.
- Construct source records from an explicit allowlist. Initial candidate fields: snapshot-local source alias, allowlisted platform enum, allowlisted observation-kind enum, modality enum, content-origin enum, and the untrusted source content. Coverage may expose only validated structural completeness/range values if the reviewer task requires them. Do not include free-form coverage notes.
- Exclude observation IDs, adapter IDs/versions, event IDs, correlation IDs, event source strings, source sequence numbers, event occurrence/receipt timestamps by default, content digests, external refs, source refs, source-artifact refs, account/context/actor/parent refs, and any pseudonym/key metadata. Do not expose raw request/target refs or worker metadata.
- Do not send a raw or pseudonymized source URI locator. The reviewer can cite only the snapshot-local source alias and text offsets.

The candidate statement/scope/reasoning and the actual source content remain untrusted text. This structured-reference boundary does not claim to detect or redact identifiers that occur inside the source content itself; the content must remain marked untrusted and downstream prompt-injection/privacy policy still applies.

### 17.3 Required transitive non-leak tests

Create a v3 cross-episode fixture whose raw sentinel values are deliberately distinct for account, context, actor, parent, external/resource URI, source URI, source-artifact URI, request ID, target ref, observation ID, event ID, correlation ID, adapter ID, and worker warning/metadata strings.

Inspect the complete canonical serialized object passed to the reviewer/provider (not a shallow field list and not only `repr` of selected provenance). Assert:
- none of the raw sentinel values or their host pseudonym outputs appear anywhere in the serialized reviewer input;
- no stable CSD event/claim/proposal identifier or content digest is passed where a snapshot-local alias suffices;
- every evidence span resolves through a snapshot-local source alias and its quote/offset still matches the immutable source content;
- repeated source use within one snapshot resolves to the same local alias, while a new review snapshot does not expose a durable cross-review alias;
- v2 review snapshots and their historical digests remain byte-for-byte compatible.

### 17.4 Current implementation status

This is a confirmed static data-flow finding and a v3 design requirement only. No runtime projection or tests have been implemented. The existing v2 reviewer path still passes the v2 provenance fields and nested claim evidence identifiers described above; do not claim that current review input already satisfies the v3 privacy boundary.


## 18. Exact v2 regression fixture and decision validator names

A second pass against the current source corrects one name used in earlier handoff wording:

- The actual decision projection validator is `CognitiveMemoryStore._apply_decision(db, event)`, not `_validate_decision_event`. It is invoked by `_apply_projection_event` during append/replay.
- The separate `_validate_decision_event_history(db, event, sequence=...)` is invoked by `get_event` for durable decision reads. Both currently query referenced evidence using SQL event type (and, in the history method, sequence) without loading each observation payload through its version-specific validator.
- Keep these as two separately tested boundaries. Do not refer to a nonexistent `_validate_decision_event` method in future implementation notes.

### 18.1 Ordinary v2 proposal regression fixture

The existing `tests/test_csd_observation_v2.py::evidence()` helper already creates a valid v2 text observation. The ordinary proposal payload can mirror the strict helper in `tests/test_csd_cognitive.py::CognitiveMemoryStoreTests.proposal()`:

- `proposal_id`
- `memory_kind`
- `candidate_content`
- `evidence_event_ids` containing the v2 event ID
- `origin: {component, version}`
- `uncertainty: {label, confidence}`
- `based_on: {state_version: 0}`
- `operation: "create"`

Append the v2 observation, append a normal `PROPOSAL_EVENT` (not `GROUNDED_PROPOSAL_EVENT`), then call `evaluate_proposal(proposal_id)`. Assert accepted outcome and that the accepted memory's `evidence_event_ids` contains the exact v2 event ID. The current failure occurs at the ordinary path's unconditional v1 `_validate_observation` call. Keep the v1 validator strict; repair the call site with version dispatch.

### 18.2 Decision evidence tamper regressions

Use an accepted ordinary decision backed by a v2 observation. For the corruption fixture, change a semantic invariant such as `untrusted` from true to false while recomputing the ordinary payload SHA-256 reference and event digest. This mirrors the existing v2 Recovery corruption test. Do not change content and recompute every self-asserted digest and then claim v2 can detect a fully self-consistent rewrite: legacy v2 has no host MAC and cannot establish authenticity against an attacker able to rewrite all ordinary hashes.

- Direct decision-read test: load the decision via `get_event(decision_event_id)`; `_validate_decision_event_history` must load the referenced observation and reject the semantically invalid v2 payload.
- Projection/Recovery test: replay the same accepted decision through `_apply_projection_event` -> `_apply_decision`; `_apply_decision` must independently revalidate extant evidence before accepting its provenance. Recovery may also reject the corrupted observation earlier in the log; add a focused direct invocation/fixture or otherwise isolate the decision validator so the test proves the evidence revalidation is not merely an incidental earlier observation failure.
- Preserve missing evidence behavior for `needs_more_evidence` / `rejected`; a present but invalid observation must fail closed and must not be downgraded to missing evidence.

No runtime or test code has been changed. These are exact test-construction notes only.


## 19. Upstream SurfCore QQ journal bounds and integration status

A static read of `integrations/surfcore-qq-journal/observation-journal.mjs` and `observation-policy.mjs` establishes the following upstream facts. They are constraints of this separate journal, not a v3 host contract:

- The journal requires an injected Node Buffer HMAC key of at least 32 bytes and an injected directory-hardening callback. It does not provision or custody the key. The code checks length/type, not cryptographic randomness or key provenance.
- Its `opaqueRef` format is `hmac:v1:<64 lowercase hex>` (72 characters). Purpose separation is supplied by fixed domain strings (QQ account, conversation-kind, sender, source-message and record). This is an existing journal format only; it does not implement the v3 canonical length-prefixed encoding, key-version lifecycle, separate attestation key or CSD MAC.
- The journal's QQ record validator requires these refs to match the opaque pattern: `record_id`, `external_ref`, `account_ref`, `conversation_ref`, and `sender_ref`. It constructs `source_ref` from the external pseudonym. These are still source-locator/identity pseudonyms and must not be copied into v3 reviewer context.
- Raw identifier strings are checked for non-empty values before HMAC but have no explicit maximum UTF-8 byte length in this journal. The adapter DTO's `_nonempty` checks likewise do not bound these fields. Do not infer a raw-reference length limit from the fixed 72-character pseudonym output.
- QQ content is configurable up to 16,000 Unicode code points (`maxRecordChars`, default 16,000). The journal defaults to a 64 MiB file cap and readPage permits 1–500 records. These bounds do not constrain Bilibili adapter DTO fields.
- The SurfCore mapper accepts content up to 256,000 Python characters, which is a wider independent limit than the QQ journal's current content policy. The worker protocol additionally imposes a 1 MiB wire-message cap and a 512 KiB request-input cap.
- The journal writes a local JSONL file and has no CSD append, CSD attestation, or production worker-host integration. Its presence must not be mistaken for the Stage 1A implementation.

### Field-bound decision ledger

| Field family | Existing upstream evidence | v3 decision |
|---|---|---|
| Raw QQ account/conversation/actor/resource refs | Non-empty only before HMAC; no explicit byte cap; pseudonym output fixed 72 chars | Raw byte cap unresolved; derive from actual platform SDK/OneBot constraints and reject before worker serialization |
| Raw Bilibili resource/actor/parent refs | SurfCore DTO mapper checks non-empty and selected semantic relationships only; no explicit byte cap | Raw byte cap unresolved; inspect actual Bilibili adapter/API source limits before setting |
| Worker request/target IDs | Worker protocol: 128 / 512 characters, not bytes; direct ObservationRequest DTO has no such upper bounds | Preserve transport caps as transport-only; separately define host nonce and opaque-ref limits in UTF-8 bytes |
| Content | QQ journal up to 16,000 code points; SurfCore mapper up to 256,000 Python characters; worker message 1 MiB | Define a single host ingestion byte budget only after accounting for UTF-8 expansion, JSON/base64 envelope overhead and multi-record batches |
| Coverage notes / warning / result metadata | Free-form DTO notes; worker warning 1,024 chars each and metadata string 1,024 chars; no privacy allowlist | Exclude from v3 reviewer/durable projection or map to host-authored allowlisted codes/fields |

No raw-reference maximum, v3 envelope maximum, nonce field maximum, key-ID maximum, or canonical payload byte limit is selected here. Each remains an explicit unresolved contract decision until its authoritative upstream bound and byte/character unit are verified.


## 20. Attestation-path audit: current state and mandatory verification choke points

### 20.1 What exists today (not v3 attestation)

The current feature-branch tree contains no v3 attestation module, no host signing/keyring implementation, no v3 observation event type, and no host-to-CSD attested append API. The only matching design artifact is this document. The existing WorkerHost returns a validated v1/v2 ObservationResult (and a separate bounded-but-not-allowlisted result_metadata tuple); it does not generate a host nonce, pseudonymize the evidence, sign an envelope, or append to CSD. The local QQ journal's HMAC references are not connected to this flow.

The cognitive store currently:
- CognitiveMemoryStore.submit_event() invokes _validate_event(event) with the default internal=False, then appends. Its supported event-type allowlist contains observation v1/v2 but no v3. Therefore the public path currently rejects a future distinct v3 event type as unsupported; this is a useful closed default, not an implementation of the required host proof.
- _validate_event(..., internal=True) is used by the internal memory-decision append path. The boolean only bypasses CSD-reserved namespaces/event types for CSD-authored decisions. It is a process-local control flag and has no cryptographic host identity semantics.
- _append_event_in_transaction(..., internal=True) is reached by the CSD decision evaluator. There is no attested observation append caller.
- _validate_event_local_shape() has explicit branches for observation v1 and v2 only. Direct reads, duplicate acknowledgement and Recovery all reuse this event-local validation entry point; no v3 verifier branch exists.
- get_event() validates payload SHA-256, canonical JSON and the ordinary event-envelope digest, then invokes _validate_event_local_shape() and decision-history checks. These hashes detect inconsistency with stored values, but are unkeyed and do not authenticate who produced the event.
- Duplicate acknowledgement first calls get_event() and validates the prior event before comparing retry fields. Once v3 exists, its attestation must be verified before returning the duplicate acknowledgement, not just the SHA-256 envelope.
- recover() parses and checks ordinary payload/envelope digests, calls _validate_event(event, internal=...), then replays projections. It currently has no attestation-key lookup or MAC verification. V3 Recovery must verify the stored envelope using a read-only verifier/keyring; it must never call the signer or any host/adapter/model/network/platform component.

There are two distinct persistence classes in core/csd: cognitive.py is the typed cognitive-memory event store described by this Stage 1A work; store.py is the older generic persistence spike and accepts generic event types. Do not mistake CSDStore.submit_event() in the generic spike for the cognitive-memory host-ingestion API, and do not route v3 around the typed cognitive store through it.

### 20.2 Required single-purpose verification interfaces

Implement one pure verification contract shared by the relevant paths, conceptually:

- verify_v3_attestation(event_envelope, keyring) -> VerifiedAttestedObservation — validates schema/version, canonical bytes, key ID/purpose, nonce shape, MAC, and v3 observation payload invariants; performs no signing and no external calls.
- A host-only creation interface owns nonce generation, identity pseudonymization and signing. CSD receives the completed signed envelope and can only verify it. The verifier must not expose raw references or pseudonyms to the reviewer projection.
- The verified result should be a narrow typed value proving that this exact envelope passed validation. Do not accept a caller-constructed boolean, internal=True, request_id, event source label, or event ID prefix as proof.

The names above are conceptual; choose concrete names only after the DTO and module ownership are finalized. Do not add a second, subtly different validator for one path.

### 20.3 Verification order at each choke point

1. Host append: host builds and signs a fresh envelope; CSD verifies it before any durable write or projection mutation. Public submit_event() must continue rejecting the v3 event type. Use a dedicated typed host-ingestion method or injected verifier capability; do not open a generic internal=True escape hatch.
2. Duplicate acknowledgement: locate the prior event, validate its durable bytes and v3 MAC/key version/purpose, and validate its event-local schema before comparing the incoming retry envelope. A duplicate is acknowledged only when both the stored envelope and the exact retry are valid and byte/field-equivalent under the idempotency contract. Never call a signer to recreate proof on retry.
3. Direct read: after loading canonical payload/envelope bytes and before returning the event, verify v3 attestation and event-local schema. The returned public DTO must not accidentally include raw host refs or key material.
4. Recovery: while holding the existing stable write snapshot, verify each v3 envelope using the read-only historical keyring and pure verifier before applying projections. No signer, adapter, model, network, platform client, or host append callback may run. A missing retired key, unknown key ID/purpose, malformed MAC, invalid nonce, or invalid payload must fail closed and leave the transaction rolled back.
5. All read helpers: internal bounded scans such as decision replay contexts and event-history helpers must not suppress v3 attestation verification when they suppress only recursive decision-context validation. Add explicit coverage for every route that returns or consumes a v3 event.

### 20.4 Nonce and idempotency ordering constraints

- Generate a fresh >=128-bit CSPRNG nonce in the trusted host for each newly created attestation envelope, not from request_id, event ID, timestamp, or deterministic observation ID.
- The exact signed envelope may be retried idempotently after a lost acknowledgement. The retry must preserve the exact nonce, canonical payload and MAC. A new observation event must receive a fresh nonce even when it refers to the same platform record.
- Do not regenerate a nonce or signature while handling duplicate acknowledgement or Recovery. Recovery is verification/replay only.
- The uniqueness rule applies to attestation nonces across distinct event IDs. Enforce it transactionally in durable storage (e.g. a unique indexed nonce digest scoped to the attestation protocol/key epoch), and distinguish an exact same-envelope retry from nonce reuse with different event bytes. Never store raw target/request refs as the nonce uniqueness key.

### 20.5 Required path matrix before implementation is considered complete

| Path | Required verifier | Must reject | Must not invoke |
|---|---|---|---|
| Host append | verify before write/projection | absent/invalid MAC, wrong key purpose/version, invalid schema/nonce | model/platform/network during CSD verification |
| Exact duplicate retry | verify stored + incoming envelope | changed bytes, nonce reuse, corrupted stored event | signer |
| Direct read | verify before returning | invalid/unknown attestation | signer, adapter, model, network |
| Recovery | verify every v3 event before projection | unknown/retired unavailable key, malformed envelope/MAC/nonce | signer, adapter, model, network, platform |
| Public submit_event | reject v3 | any caller-supplied v3 event | no bypass through internal=True |

This section is a static implementation contract. No v3 runtime code or tests currently implement these paths.


## 21. Key custody, module ownership and typed ingress contract

### 21.1 Authentication primitive decision

Use asymmetric event attestation rather than a shared HMAC key for the Host-to-CSD trust boundary:

- Host holds an Ed25519 private signing key and signs the canonical v3 envelope.
- CSD receives only the pinned public-key verification registry. It can verify historical events but cannot mint a valid signature using its verification material.
- Identity pseudonymization remains HMAC-SHA-256 with an independent random secret key. Never reuse the Ed25519 private key, public key, identity HMAC key, QQ journal key or platform bearer credential for another purpose.
- The signature covers the canonical envelope fields and the complete canonical v3 payload, excluding only the signature bytes themselves. It binds protocol/canonicalization version, event identity/type/time/source, host-created nonce, registered adapter/platform binding, identity-key ID/version and all pseudonymized evidence fields.
- The algorithm name and key ID/version are explicit and allowlisted. No algorithm negotiation or downgrade based on untrusted event input.

Reason: HMAC requires the same secret to sign and verify. Giving that secret to CSD would also give CSD the cryptographic ability to forge Host events. Asymmetric verification preserves the desired one-way capability boundary.

The repository currently has no cryptographic runtime dependency manifest and the hosted workflow does not install a crypto package. Ed25519 is the selected protocol direction, but implementation must first choose and pin a maintained implementation (likely the cryptography package), add deterministic dependency installation to CI, and test both supported Python 3.12 platforms. Do not implement Ed25519 manually or silently fall back to HMAC if the dependency is unavailable.

### 21.2 Key ownership and lifecycle

| Key material | Owner / use | Persistence and rotation |
|---|---|---|
| Identity HMAC secret | Trusted Host only; HMAC-SHA-256 pseudonymization | Random 256-bit key; active key ID/version pinned for Stage 1A. No automatic rotation. Retain old identity keys while durable pseudonyms from that version may need to be correlated or reproduced. |
| Attestation private key | Trusted Host signer only; Ed25519 signing | Randomly generated by a cryptographic library/OS CSPRNG. Active key ID/version only for new events. Never supplied to worker, CSD, model, plugin or database. |
| Attestation public keys | CSD verifier; verify-only | Retain every public key version referenced by durable events. Old public keys remain verify-only indefinitely unless a verified migration proves no event references them. |
| Key registry metadata | Host bootstrap / verifier configuration | Contains key IDs, versions, algorithm, purpose, status and public-key bytes/fingerprints only. No secret bytes. Trust registry must be anchored outside the mutable SQLite database; storing an untrusted public key beside the event it verifies would let a database editor replace both. |

Key-provider interface ownership:
- IdentityKeyProvider: Host-only pseudonymize(purpose, platform, raw_ref) operation; no key-byte getter.
- AttestationSigner: Host-only sign(canonical_envelope) operation; private key never leaves the provider.
- AttestationVerifier: CSD-facing verify-only operation backed by a pinned public-key registry. It has no signer reference or private key.
- HostObservationIngestor: owns request/manifest binding, worker response validation, identity transformation, nonce creation and signature creation; it alone calls the CSD host-ingestion facade.
- CognitiveMemoryStore: accepts only a verified-attestation capability/result on its dedicated v3 path; ordinary public submit_event() continues to reject v3.

These are module/capability boundaries against the worker and accidental misuse, not protection against arbitrary hostile code execution in the same trusted Python process. Worker isolation remains a separate requirement.

### 21.3 OS custody and backup/restore

- Production secret storage must use an OS-protected secret provider. On Windows 11, evaluate DPAPI/Windows Credential Manager with a restrictive ACL on the host-owned key directory; do not store plaintext secrets beside the SQLite DB or in repository config. The exact provider is not implemented or yet proven.
- Windows user-scoped protection is tied to the Windows user/profile and may not be portable to another machine/account. A restore plan therefore needs an explicit user-controlled encrypted recovery export or supported OS credential migration. Never silently create a new identity key when the old key is unavailable.
- Missing identity key: stop new ingestion and report a generic host-authored unavailable-key code; do not generate a replacement or persist raw IDs as a fallback.
- Missing attestation private key: stop new signing. Existing history remains verifiable from the public-key registry.
- Missing historical public key: direct read and Recovery of events referencing it fail closed; do not skip verification.
- SQLite database and key registry must be backed up as one logical recovery set. Use SQLite's online backup API or a coordinated quiesced checkpoint/backup procedure; do not copy only the main .db file while WAL may contain committed pages. Verify restore by opening the restored database, validating the key registry trust anchor, and replaying all v3 signatures before accepting it.
- Key rotation is an explicit migration operation, never startup housekeeping. Identity-key rotation changes pseudonyms and requires a planned dual-key/alias migration; Stage 1A pins the active identity version. Attestation signing-key rotation is simpler: new events use a new key ID/version, while old public keys remain in the verify-only registry.

### 21.4 Typed DTO and trust transitions

| Type / boundary | Allowed contents | Forbidden contents / rule |
|---|---|---|
| RawObservationRequest (Host-to-Worker) | Minimum raw platform refs required to read the requested resource; host-generated request context | No keys, CSD handle/path, accepted-memory state, or subject authority |
| UntrustedWorkerObservation (Worker-to-Host) | Worker response, raw refs, evidence, coverage and diagnostics as untrusted transport data | No worker-supplied field is authoritative for Host source, adapter manifest, event ID, nonce, key ID or signature |
| HostValidatedObservation (transient Host only) | Worker result after exact request/manifest/platform/target binding and schema validation | Must not be logged, serialized into model/reviewer context, or persisted with raw refs |
| PseudonymizedObservationV3 | Allowlisted observation semantics, untrusted content, content digest, bounded coverage codes, HMAC pseudonyms and identity-key metadata | No raw refs, worker warning/error text, raw URI, worker metadata, or untrusted IDs as event/correlation IDs |
| AttestedObservationEnvelopeV3 | Canonical event envelope, host nonce, pseudonymized payload, signature algorithm/key ID/version/signature | No private key, raw platform ref, request target, source locator, or signer diagnostics |
| VerifiedAttestedObservation (CSD-only result) | Narrow typed value returned only after public-key signature and v3 schema verification | No caller-supplied verified flag, no internal=True proof, no raw refs or private key |
| ReviewerProjectionV3 | Snapshot-local aliases, allowlisted enums, approved content and validated local text spans | No persistent CSD IDs, identity pseudonyms, key metadata, raw/pseudonymized locators or worker free text; retain §17 rules |

Raw request refs exist only for the minimum Host-to-Worker read operation. The Host transforms them before any CSD append, prompt/reviewer construction, durable metadata, logs, telemetry or diagnostics. Content text remains untrusted and is not claimed to be PII-scrubbed.

### 21.5 Open implementation gates

Before code:
1. Confirm the actual Host process boundary and ensure the worker/plugin cannot access either secret provider or signer.
2. Select/pin the Ed25519 implementation and add dependency installation to the Ubuntu/Windows workflow.
3. Select and test Windows secret custody plus recovery export; verify ACL behavior under the actual DSH/SurfCore launch identity.
4. Define a trust-anchored public-key registry format and backup/restore test.
5. Finalize canonical signature bytes, nonce encoding, event schema and per-field UTF-8 byte limits from authoritative upstream constraints.

This section records the protocol and module ownership decision; no key provider, signer, verifier, DTO or v3 runtime implementation is present yet.


## 22. Existing Windows worker boundary — key isolation audit

Static source review of the current Windows worker implementation found useful controls already present:

- windows_environment.py builds an explicit environment allowlist. It includes only OS/runtime paths and Python safety flags; arbitrary parent environment variables (including typical secret variables) are rejected.
- windows_process.py launches the worker suspended, assigns it to the configured Job Object before resuming, and uses explicit inherited stdio handles rather than inheriting arbitrary host handles.
- windows_appcontainer.py / startup / job / ACL components configure an AppContainer with an empty capability set, constrained resource/CPU limits and controlled access to the staged runtime and worker temporary directories.
- worker_entrypoint.py uses a fixed dispatch table and a host-selected dispatch key. It does not accept module paths, dynamic imports, shell commands or request-controlled callables.
- The worker receives its bounded request through the pipe. Raw target/resource refs required for the read operation may therefore cross the Host-to-Worker transport, but no key bytes, CSD database handle/path or signing capability should be included.

Important limitations:
- WorkerHost itself is an injected-executor orchestration layer; it does not create a process or sandbox. The Windows process components and their tests exist, but this static review does not establish that the production application currently wires a complete Windows executor into WorkerHost and the actual SurfCore/DSH runtime.
- The explicit environment allowlist is a useful defense against accidental secret inheritance, not proof that a worker can never access host resources. The actual AppContainer ACL, token, inherited handles, staged runtime and process wiring must be tested end to end.
- Do not place identity-key files, private signing keys, credential-vault handles, or key-provider paths in worker arguments, environment, request payload, staged runtime, temp directories or inherited handles.
- Host must complete pseudonymization and signing after receiving and validating the worker response. Worker-produced HMAC-shaped values, metadata or request IDs are not trusted proof.

Implementation consequence: keep IdentityKeyProvider and AttestationSigner in the trusted host process; give the worker only the minimal read request and stdio transport. Give CSD only the AttestationVerifier backed by pinned public keys. The host must reject any future launch-plan/environment change that introduces secret-bearing variables or handles.

This is a static source review, not evidence of a live DSH/SurfCore production connection or a completed end-to-end security test.


## 23. Worker production execution-chain audit — 2026-11-29

### 23.1 Scope and evidence boundary

Static review was performed against the live feature-branch tree at pre-audit HEAD `414a2633307bfcc9d90db520181460798b027924`. The complete Git tree contains 169 tracked paths. Production Python modules are limited to the adapter, worker-backend, CSD, and Life Engine packages; there is no DSH/SurfCore application entrypoint, runtime composition root, plugin loader, or deployed SurfCore package source in this repository. The separate `integrations/surfcore-qq-journal/` directory is a local JSONL reference implementation, not the production worker ingress.

This absence is decisive: repository code can prove the presence and behavior of isolated components, but cannot prove how the external DSH/SurfCore installation constructs or invokes them. No local DSH/SurfCore process was available to inspect in this static audit.

### 23.2 Actual repository call chain

The repository currently implements these disconnected pieces:

1. `ObservationAdapterRegistry.register()/observe()` is an in-process registry/dispatcher. Its module docstring explicitly says it is not a process sandbox and registered adapters are host-loaded trusted code.
2. `WorkerBackedObservationAdapter` receives an already-constructed `WorkerHost`. It does not create an executor or process.
3. `WorkerHost` receives a required injected `WorkerExecutor` object and calls its `execute(payload, timeout_seconds, max_response_bytes)` method. It explicitly creates no subprocess or sandbox. It validates response bytes/protocol and maps them into an `ObservationResult`.
4. `worker_entrypoint.py` is the fixed child-side offline dispatch program. It reads one bounded request from stdin, uses the fixed `DISPATCH_TABLE`, and writes one response to stdout. It is not a process launcher.
5. Windows backend modules provide low-level primitives: runtime bundle verification/staging, environment construction, AppContainer profile/capability structures, ACLs, Job Objects, stdio pipes, suspended `CreateProcessW` launch, and bounded stdio supervision. `launch_appcontainer_worker()` is a function, not a `WorkerExecutor` implementation or application factory.
6. `adapters/csd_mapping.py` maps an `ObservationEvidence` into a v2 `CognitiveEvent`. It does not append it. No production composition layer connects this mapping, WorkerHost, a concrete executor and the typed CSD store.

The checked-in WorkerHost tests instantiate a `FakeWorkerExecutor`; they prove the injected protocol orchestration only. The source tree contains no concrete production `WorkerExecutor` and no construction call that assembles `WorkerHost` with the Windows process/AppContainer primitives.

### 23.3 Answers to the production-path questions

**Q1 — Does the production path really create an isolated process?**

Not proven; no production process-creation caller exists in the repository. The Windows `launch_appcontainer_worker()` primitive does call `CreateProcessW` with `CREATE_SUSPENDED`, assigns the process to the Job Object before resuming its thread, and uses an explicit inherited-handle list. This is a low-level implementation, not proof that DSH/SurfCore invokes it.

**Q2 — Does production actually select the Windows executor?**

No concrete Windows executor or executor factory/registry is present in this repository. `WorkerHost` accepts an arbitrary injected object satisfying the protocol. The checked-in tests use a fake executor. Therefore OS selection, platform fallback behavior and the production executor choice are all unverified. Do not describe Windows AppContainer as active in production.

**Q3 — Can plugins/Workers reach identity keys or signing services?**

No identity HMAC provider, Ed25519 signer, keyring, secret-storage service or attestation implementation exists yet, so there is no repository implementation for a Worker to call. The current Windows environment builder rejects unknown variables and its allowlist does not include key-specific variables. The launcher explicitly supplies only the three child stdio handles through its inherited-handle list; AppContainer setup supports an empty capability set. These are useful least-privilege controls in the component code.

However, the external production composition and runtime token/ACL/handle state are not available here. It is therefore not possible to prove what external DSH/SurfCore host services, files, handles or IPC endpoints are reachable in the installed application. Keep key services out of Worker composition entirely; do not pass key bytes, signer objects, credential handles, CSD paths/handles or key-provider IPC endpoints to the worker.

**Q4 — Can a WorkerResponse enter CSD without Host validation?**

There is no implemented WorkerResponse-to-CSD production call chain to inspect. Within the isolated orchestration code, `WorkerHost` decodes the response, enforces protocol/request binding, and constructs an `ObservationResult`; `WorkerBackedObservationAdapter` additionally checks evidence platform and target. The worker process itself receives only bounded request bytes and returns bytes over stdio; it has no CSD store object in this protocol.

There is nevertheless an important separate trust gap: `CognitiveMemoryStore.submit_event()` is a public in-process API that accepts supported observation v1/v2 events after schema/hash checks, without Host attestation. `observation_evidence_to_csd_event()` can construct such a v2 event from an `ObservationEvidence`. Any code already holding a CSD store reference can construct/map and submit an observation event without passing through WorkerHost. This is not evidence that an untrusted child process currently has that reference; it means the v1/v2 persistence API itself does not establish Host provenance. The planned v3 public-submit rejection and dedicated verified Host-ingestion capability remain necessary.

### 23.4 Warning, result metadata and coverage-note flow

- **Warnings:** worker protocol decoding copies `WorkerResponse.warnings` unchanged into `ObservationResult.warnings`. Count and string length are bounded, but the text is not privacy-filtered. No current CSD mapper field persists warnings, and no production caller/logging route is present in this repository. Do not forward or persist worker warning strings on the future v3 path; map recognized conditions to Host-authored allowlisted codes.
- **Result metadata:** `WorkerHost.observe_with_metadata()` returns the worker's bounded scalar metadata unchanged in `WorkerHostResult.result_metadata`. The ordinary `WorkerHost.observe()` / `WorkerBackedObservationAdapter.observe()` path discards that metadata, but callers using the detailed method can receive it. The SurfCore metadata validator checks the expected QQ cursor schema and checkpoint relationship; it does not pseudonymize identifiers. No production cursor persistence/ingestion caller exists here.
- **Coverage notes:** unlike warnings and result metadata, coverage notes are carried in `ObservationEvidence`, serialized by the worker protocol, mapped by `observation_evidence_to_csd_event()` into the v2 payload, and accepted as arbitrary non-empty strings by the v2 CSD schema. Thus a caller that maps and submits the event can durably persist free-form worker-originated notes. They are bounded structurally but not constrained to a safe vocabulary. Exclude them from v3 durable/reviewer projections or replace them with Host-authored allowlisted values.
- **Raw identifiers:** the v2 mapper also copies structured account/context/actor/parent/external/source/artifact references and observation IDs into the event. That is legacy v2 behavior, not pseudonymization. Do not present v2 as satisfying the Stage 1A identity privacy boundary.

### 23.5 Audit disposition and next gate

| Question | Repository finding | Production status |
|---|---|---|
| Process creator | Low-level Windows `CreateProcessW` helper exists; no caller/factory | Unverified |
| Windows executor selection | No concrete `WorkerExecutor` or production composition root | Not implemented in repository |
| Worker key access | No key services exist; environment/handle controls are restrictive | External runtime reachability unverified |
| WorkerResponse -> CSD | No direct production wiring; public v1/v2 CSD append can be called by other in-process code without attestation | Host provenance not enforced for v1/v2 |
| Warnings | Forwarded unchanged to ObservationResult; not currently mapped to CSD | No production persistence caller found |
| Result metadata | Returned unchanged by detailed WorkerHost API; ordinary observe path drops it | No production persistence caller found |
| Coverage notes | Mapped into v2 CSD payload and schema-accepted | Can be durably persisted through v2 mapping + public submit |

No code or test files were changed in this audit. No tests were run. This is a static repository audit, not a DSH/SurfCore runtime or AppContainer token/ACL verification. The next implementation gate is to define one trusted Host composition/ingestion boundary and ensure only it can convert validated worker output into attested CSD v3 events; keep v1/v2 explicitly legacy/unattested and close any unintended direct-ingress route. Before implementing that boundary, obtain the external DSH/SurfCore composition details or a local runtime trace so the integration point is not guessed.



### 23.6 Follow-on CSD append, direct-read, decision-history and replay audit

A focused read of `core/csd/cognitive.py` confirms several distinctions that must be preserved when implementing the Host attestation gate:

- `submit_event()` calls `_validate_event()`; for v2 it invokes `_validate_observation_v2_event()` immediately. For v1, local schema validation is performed by `_apply_projection_event()` inside the append transaction. Therefore the v1/v2 public-submit route is not a pure hash-only write, but it is still an unauthenticated in-process observation ingress.
- `_validate_observation_v2()` checks the complete payload shape, content digest, timestamps, provenance field pairing, coverage structure and `untrusted is True`. Its `coverage.notes` rule only requires a list of non-empty strings. It does not provide privacy scrubbing, pseudonymization, allowlisting or Host provenance.
- Direct read and duplicate acknowledgement call `get_event()` and `_validate_event_local_shape()`; Recovery calls `_validate_event()` and then `_apply_projection_event()`. These paths revalidate observation v1/v2 schemas. That protects structural integrity, but cannot distinguish a Host-attested event from an arbitrary caller-submitted event because v1/v2 carry no verified Host attestation.
- `_validate_decision_event_history()` checks that referenced evidence IDs exist, precede the decision, and have an observation event type. It does not call `get_event()` for each observation row or independently invoke the observation payload validator there.
- `_apply_decision()` similarly checks evidence existence and event type, proposal binding, state version and decision semantics, but does not independently validate the referenced observation payload before applying the projection. It relies on other event-read/replay integrity paths.
- `_apply_projection_event()` validates an observation event when the observation itself is replayed. This is not a substitute for validating every evidence payload at the exact decision/replay boundary, especially for direct decision history verification and any future alternate projection entrypoint.

This confirms the previously tracked gap: decision history and `_apply_decision()` should share an explicit helper that loads each referenced observation through the authoritative integrity path and verifies its event-local schema/semantics at the decision's historical sequence. The helper must preserve legitimate missing-evidence outcomes (`needs_more_evidence` / `rejected`) and reject future-sequence, wrong-type, corrupt, malformed or unattested-as-required evidence. Do not silently make this change while the attested v3 ingestion contract is still being designed.

### 23.7 Security interpretation

- Event hash integrity answers “were these stored bytes changed?” It does not answer “who was authorized to submit this observation?”.
- Schema validation answers “does this payload have the expected shape?” It does not answer “did a trusted Host validate and pseudonymize it?”.
- A v2 `untrusted: true` marker is a statement in caller-controlled payload data, not a cryptographic attestation.
- Therefore v1/v2 must remain explicitly legacy/unattested. New v3 acceptance should require a verifier-backed attestation and a trusted Host-only ingress capability; public callers must not be able to manufacture the attestation or provide a self-selected trust key.


## 24. DSH / SurfCore pinned-source production composition audit — 2026-11-29

### 24.1 Exact public source baselines

This pass used the exact versions already established for the owner's installation; it did not ask the owner to export files again.

- SurfCore v0.8.8, tag commit: 0deb8261afe4c31b3127759ee4de36a1439cf422.
- DSH dsh-v0.2.2-rc.3, tag commit: 38a6a5c965aa99ab525161efb7cc5cf1fe62fced.
- Relevant SurfCore files: plugins/surfcore/package.json, plugins/surfcore/lib/index.js, plugins/surfcore/lib/extensions.js, plugins/surfcore/lib/bridge.js, and plugins/surfcore/lib/scheduler.js.
- Relevant DSH files: docs/subsystems/sandbox.zh.md, packages/sandbox/sandbox-windows-acl/README.zh.md, and packages/sandbox/sandbox-windows-acl/src/runner.ts.

The source tree and call sites below are repository-proven for these tags. They do not prove that the currently installed local files are byte-identical to those tags or reveal the owner's current bili.config.json override.

### 24.2 What SurfCore actually loads and starts

1. plugins/surfcore/package.json declares main: ./lib/index.js. That module exports apply(ctx) and injects DSH services webServer, connection, and sessionController. This is the DSH-host plugin entrypoint; it is not a Worker process entrypoint.
2. apply(ctx) constructs PlatformRegistry and ExtensionHost in the plugin runtime. It registers platform status and supplies memory/alignment/bridge APIs to the extension host.
3. ExtensionHost.activate() loads enabled extension entries with Node's dynamic import(), then directly awaits activateFn(api). It does not spawn a process, create a Worker thread, or apply an OS sandbox. Example extensions are disabled by default and require explicit enablement, but enabled extension code executes with the DSH plugin process's ambient Node privileges.
4. The extension API explicitly exposes paths including dshState, qqConfig, biliConfig, and biliCred. Since the module is imported in-process and can use Node built-ins, this API is not a security boundary against a malicious or compromised extension. Treat installed/enabled extensions as trusted host code; never place untrusted adapters in this extension loader and assume they are sandboxed.

### 24.3 The real child process is the QQ bridge, not the QQBOT Worker

plugins/surfcore/lib/bridge.js:start() does create a separate Node child process:

- It starts src/bridge.js using spawn(nodeExe, ...), detached with ignored stdio.
- It constructs the child's environment as { ...process.env }, then optionally overrides DSH_WEB_URL.
- This is a process boundary for the QQ bridge's lifecycle, but the source does not apply a restricted environment allowlist, Job Object, restricted token, AppContainer, or QQBOT Worker protocol to that child.

Therefore the accurate distinction is:

- QQ bridge child process: present in SurfCore.
- Dedicated untrusted observation Worker / concrete WorkerExecutor / WorkerHost production composition: absent from the inspected SurfCore v0.8.8 tree.
- QQBOT AppContainer Worker integration: not wired by this SurfCore entrypoint.
- Do not mistake spawn(src/bridge.js) for the missing Worker executor.

### 24.4 DSH sandbox is a separate capability, with a significant SurfCore default

In SurfCore plugins/surfcore/lib/scheduler.js:

- applySessionPermissionTo() changes one Bilibili DSH session through ctx.permissionPresets.set(session, target).
- ensurePermission() reads config().agent?.sandbox || 'danger-full-access' and applies it during session setup/ticks; the session/created listener applies the same configured target before the first prompt.
- Thus the code default is danger-full-access; an explicit bili.config.json value can override it. This audit cannot infer the owner's current local override.

The exact DSH dsh-v0.2.2-rc.3 sandbox contract says:

- Sandbox modes govern file effects, not network or process visibility.
- danger-full-access bypasses confinement; the consumer directly spawns the original argv instead of invoking the sandbox.
- The Windows dsh-sandbox-windows-acl backend uses a WRITE_RESTRICTED restricted token, Low integrity and ACL grants for write confinement. Its own documentation describes partial enforcement and says read-side/network isolation require other mechanisms. This is not the QQBOT AppContainer worker implementation.

This is a real security-relevant default, not proof that the owner's current Bilibili session is unrestricted: the local config override and actual session state remain unverified. Before using Bilibili autonomous actions as a trusted integration path, inspect the effective setting and the actual tools available to that session. Do not silently change the owner's configuration in this audit.

### 24.5 Answers to the production-chain questions

| Question | Pinned-source finding | Disposition |
| --- | --- | --- |
| Does SurfCore create a process? | Yes: it spawns the QQ bridge src/bridge.js. | Not the observation Worker; child inherits the full parent environment. |
| Does SurfCore select QQBOT's Windows executor? | No such WorkerExecutor/factory/registry or CSD adapter composition appears in the v0.8.8 source tree. | Not wired. |
| Is extension code isolated from DSH secrets? | No: enabled extensions are dynamically imported in-process; the API exposes the Bilibili credential path and DSH state/config paths. | Extensions are trusted host code, not a sandbox. |
| Does a WorkerResponse enter CSD through a Host-verified route? | SurfCore v0.8.8 has no QQBOT WorkerResponse/CSD ingestion route. | No production integration exists to validate. |
| Does DSH's sandbox supply the missing AppContainer boundary? | No: it is a separate per-command file-effect sandbox; danger-full-access bypasses it, and the Windows backend is restricted-token/ACL based. | Do not reuse it as proof of QQBOT Worker isolation. |

### 24.6 Architecture consequence and next gate

- Do not integrate QQBOT by loading WorkerHost, platform adapters, or untrusted code into SurfCore's apply(ctx) or ExtensionHost and calling that isolation.
- A future integration needs a dedicated trusted Host composition root that launches a concrete Worker process with a minimal environment and explicit handles, applies the intended Windows isolation, validates the response, pseudonymizes/attests it, and alone owns the CSD v3 append capability.
- The current SurfCore bridge launcher is not reusable as that Worker launcher without redesign: its full process.env inheritance violates the intended least-privilege worker boundary.
- Keep CSD v1/v2 explicitly legacy/unattested. The public in-process v1/v2 ingress and decision-evidence semantic-validation gaps in §23.6–§23.7 remain open.
- No source/test files were changed and no tests were executed. This is pinned-source static analysis, not a local runtime trace, AppContainer token inspection, or verification of the owner's effective Bilibili permission override.


## 25. Ordinary memory proposal v2-evidence validator dispatch defect — 2026-11-29

### 25.1 Source path

Static inspection of the current branch identifies a concrete validator dispatch defect:

1. A v2 observation is accepted by the observation append/projection path through _validate_observation_v2_event().
2. When an ordinary PROPOSAL_EVENT is appended, _validate_existing_evidence_history() allows both OBSERVATION_EVENT and OBSERVATION_EVENT_V2. For an existing observation it calls get_event(), which follows the event's authoritative local integrity path and validates v2 with _validate_observation_v2_event().
3. Later, evaluate_proposal() iterates ordinary proposal evidence IDs. It explicitly accepts either OBSERVATION_EVENT or OBSERVATION_EVENT_V2 by event type, but then unconditionally calls _validate_observation(evidence_record["payload"]).
4. _validate_observation() is the strict v1 validator: it requires exactly the six v1 keys observation_id, observation_kind, content, source_ref, observed_at, and coverage. A valid v2 payload contains the additional provenance, digest, timing, modality, and trust fields, so it fails the v1 exact-key check.

Relevant source locations in core/csd/cognitive.py at this audit:

- _validate_existing_evidence_history(): around lines 549–576.
- _validate_observation() and _validate_observation_v2(): around lines 1240–1365.
- _validate_observation_v2_event(): around lines 1367–1375.
- _apply_projection_event() dispatches v1 and v2 separately: around lines 1700–1720.
- evaluate_proposal(): around lines 2226–2280; the unconditional v1 call is around line 2272.

### 25.2 Why this is a real defect, not merely missing support

The ordinary proposal path explicitly permits v2 event types before applying the wrong validator. The grounded-memory path has a separate _evaluate_grounded_claims() branch and correctly dispatches v1/v2 validation based on the referenced observation event type. Therefore v2 observation support exists elsewhere in the same CSD implementation, but ordinary memory proposals do not correctly share that dispatch.

The expected consequence is that an ordinary proposal may be successfully appended with a valid v2 evidence reference, then raise ValueError during evaluate_proposal() instead of reaching its normal accepted/rejected/needs_more_evidence decision. This conclusion follows from the exact-key v1 schema and the unconditional v1 call; it has not been reproduced by running the test suite in this audit.

### 25.3 Test coverage gap

- tests/test_csd_observation_v2.py covers v1/v2 append and Recovery, and test_grounded_pipeline_can_use_v2_text_observation() proves the grounded pipeline can evaluate a v2-backed proposal.
- tests/test_csd_proposal_pipeline.py exercises ordinary MemoryProposalPipeline evaluation only with a v1 observation fixture.
- No inspected test combines an ordinary PROPOSAL_EVENT / MemoryProposalPipeline proposal with a valid OBSERVATION_EVENT_V2 evidence event.

### 25.4 Required correction and regression gate

When code changes are permitted, add one shared observation-event validator dispatcher that accepts a complete CognitiveEvent (or event type plus payload) and calls the exact v1 or v2 validator. Reuse it at ordinary proposal evaluation and the other evidence-validation boundaries; do not duplicate ad hoc event-type branches.

Add a focused regression that appends a valid v2 observation, creates an ordinary memory proposal referencing it, and asserts deterministic evaluation reaches the expected outcome. Include a malformed/tampered v2 control case proving the v2 validator still rejects invalid content. Keep the separate decision-history and _apply_decision() referenced-evidence integrity gap from §23.6 open until the shared historical evidence helper is implemented.

No source/test change or test execution was performed. This is a source-level defect finding. Do not mark the proposed regression as passing. The Billing/Actions gate remains in force.


## 26. Cross-episode reviewer input still exposes stable internal identifiers — 2026-11-29

### 26.1 Confirmed projection behavior

The cross-episode review pipeline has useful safeguards: it re-resolves accepted claim lineage in a historical snapshot, checks quote locators against immutable source content, bounds source sizes, excludes account_ref, and gives the provider no CSD mutation handle. However, its reviewer DTO is not yet a complete de-identified projection.

In core/csd/cross_episode_review.py:

- _build_review_snapshot() includes proposal_id, proposal_event_id and proposal_sequence in the provider's review_input.
- It passes each complete resolved item["claim"] mapping into supporting_references / counter_evidence_references. resolve_accepted_claim_reference() returns the persisted claim object, which contains claim_id and evidence entries carrying durable event_id values.
- _source_evidence() includes durable event_id, event_type, sequence, occurred_at and source in each source record.
- Its v2 provenance allowlist still includes observation_id, adapter_id, external_ref, source_ref, source_artifact_ref and content_digest, among other fields. These values can be stable, linkable resource/record identifiers even though account_ref itself is omitted.
- evidence_spans also includes evidence_event_id, another durable event identifier.
- The model-selected support/counter reference keys (support-01 / counter_evidence-01) are local aliases, but the rest of the DTO still carries persistent identifiers.

The current test test_review_input_excludes_opaque_account_identity only asserts that the literal account_ref field name is absent. It does not assert absence of event IDs, observation IDs, claim IDs, proposal IDs, external/source/artifact references, adapter identity or content digests.

### 26.2 Why the existing account exclusion is insufficient

The provider receives stable identifiers that can correlate the same CSD records across separate review calls or expose internal storage lineage to an external model endpoint. A resource URL or external_ref may itself embed a platform message/post ID or user-related token. A content digest can also become a stable cross-call correlator.

This does not mean the reviewer has direct CSD access: the provider protocol still receives a bounded mapping and no store/action capability. The finding is narrower and concrete: the data projection itself discloses more persistent identity/lineage metadata than the reviewer needs to judge claim support.

The current contract text in §3.7 says opaque account identity references are excluded. That statement is literally true for account_ref, but it must not be read as a guarantee that all stable identifiers are absent. This section narrows/corrects that assurance.

### 26.3 Required reviewer DTO boundary

Before any external reviewer is used with real user data:

1. Build a dedicated reviewer-only claim DTO from an explicit field allowlist. Do not pass the complete persisted claim mapping.
2. Replace proposal, claim, source-event, observation and evidence-span IDs with aliases scoped to the exact proposal snapshot. The provider needs stable references within one review input, not durable CSD identifiers.
3. Keep the alias-to-canonical-ID map only in the trusted host's in-memory snapshot. Never place that map in the prompt, provider response, durable review payload, logs or model-visible diagnostics.
4. Remove external_ref, source_ref, source_artifact_ref, observation_id, adapter-specific record IDs and content_digest unless a separately justified, non-identifying semantic field is required. A regex or "opaque-looking" string is not proof of safe identity handling.
5. Preserve only the source semantics needed for review (for example modality, bounded content, quote span, and carefully selected coarse provenance). If chronology matters, prefer relative ordering or coarse time information over durable sequence IDs and exact timestamps.
6. Recompute the same reviewer DTO and digest deterministically at the same historical proposal boundary, while preventing aliases from becoming persistent cross-proposal identifiers.

### 26.4 Regression requirements

Add tests that serialize the complete provider input and assert it contains none of the durable IDs or identity-bearing reference values listed above, including nested claim evidence. Assert that every claim/source relationship remains resolvable through the in-memory alias map and that the provider can select only aliases from the current snapshot. Include two different proposal snapshots sharing one source event to verify the provider-visible aliases do not create a durable cross-proposal join key.

No source/test changes or test execution were performed. This is a confirmed source-level projection gap; the existing account_ref-only test is insufficient evidence of full de-identification. Keep it open alongside the CSD v2 validator dispatch and Host-attestation gaps.


## 27. Decision-history evidence validation is metadata-only at two boundaries — 2026-11-29

### 27.1 Direct decision reads

get_event() validates the requested decision event's own payload/envelope, then invokes _validate_decision_event_history() for decision event families. In the DECISION_EVENT branch, _validate_decision_event_history() currently:

- verifies that the proposal event exists, precedes the decision and is read through get_event();
- verifies the decision's evidence_event_ids equal the historical proposal's evidence references;
- queries each evidence row for sequence and event_type;
- checks that evidence precedes the decision and that its event type is an observation, except that a rejected outcome may retain disallowed-type evidence;
- allows missing evidence only for needs_more_evidence or rejected outcomes.

It does not call get_event() for each existing evidence row. Therefore it does not independently re-check the referenced observation's payload digest, canonical serialization, event envelope digest, v1/v2 schema, or observation event identity/source at this decision-read boundary.

### 27.2 Projection/replay decision application

_apply_decision() repeats the same pattern: it loads the expected evidence IDs from the proposal, queries only event_type for each reference, permits missing evidence for needs_more_evidence/rejected, and rejects a disallowed type for other outcomes. It does not load each existing observation through get_event() or call the authoritative v1/v2 observation validator before applying the decision projection.

Sequential Recovery currently replays prior observation events through their own projection validation, which is useful, but it is not a substitute for a shared decision-boundary evidence contract. Direct decision reads and any alternate projection/replay entrypoint should not rely solely on a prior event having been validated elsewhere.

### 27.3 Required shared helper

Implement one helper used by both _validate_decision_event_history() and _apply_decision():

1. Resolve each referenced evidence row at the decision's historical prefix and verify it precedes the decision.
2. For every existing event, call the authoritative event read/integrity path (or an equivalent transaction-local helper that performs the same payload digest, event digest, canonical JSON, event-local schema and identity checks).
3. Require observation v1/v2 types for outcomes that rely on observation evidence. For rejected outcomes, preserve the ability to record a wrong-type or missing reference as the reason for rejection only if the referenced existing event itself passes its own integrity/schema validation.
4. Preserve missing-evidence outcomes for needs_more_evidence and rejected; do not silently turn a corrupt or malformed existing event into a missing-evidence case.
5. Share the exact same rules between direct read, append validation, projection application and Recovery. Avoid duplicated validators with subtly different rules.

This helper must also use the event-type-aware v1/v2 validator dispatch required by §25. A valid v2 event must not be passed to the v1-only validator.

No source/test changes or tests were run. This section confirms the current source boundary; it does not claim that normal Recovery can accept a corrupt observation replay. The risk is that decision-history validation/application itself does not independently validate the referenced evidence it relies upon.


## 28. Host-only v3 attestation and trusted CSD write — implementation-boundary audit (2026-11-29)

### 28.1 Existing controls and what they prove
The current worker stack has meaningful isolation/protocol controls:
- fixed worker dispatch table and host-selected dispatch key;
- bounded protocol-v4 messages, exact response schema, response request/adapter ID+version binding;
- explicit Windows environment allowlist;
- suspended process launch, Job Object assignment before resume, AppContainer with empty capability list, explicit pipe inheritance.

These controls reduce worker capability and constrain transport. They do not authenticate the Host, make worker-provided IDs authoritative, or prove that a CSD write came from the trusted ingestion path.

### 28.2 Confirmed missing production composition
At current audited HEAD:
- `WorkerHost` accepts an injected executor and returns a validated `ObservationResult`; it does not create a process, pseudonymize, sign or append to CSD.
- Platform/target binding is checked by `WorkerBackedObservationAdapter` after WorkerHost returns. The future signer/ingestor must perform and own the complete binding before signing, not rely on a downstream wrapper.
- Worker response fields include observation IDs and provenance references. Surfcore mapping computes observation IDs with unkeyed SHA-256 over platform/account/record identity.
- `observation_evidence_to_csd_event()` derives CSD event/correlation IDs from adapter + worker observation ID and copies raw account/context/actor/external/source/artifact references into v2 payload.
- CSD public `submit_event()` accepts legacy observation v1/v2. No v3 event family, signer, verifier/keyring, typed verified-attestation result or dedicated Host append method exists. The typed event allowlist rejects unsupported v3 rather than providing a hidden route.
- `internal=True` is not a Host trust credential; it only supports CSD-owned internal decision events.
- No production composition root joins the existing Worker isolation components to Host key custody and a v3 CSD append.

### 28.3 Required production process boundary
SurfCore extensions are loaded in-process by DSH. Therefore the Host signer and identity secrets must not be embedded in a SurfCore extension or any process that loads third-party extensions.

The intended production shape is a dedicated QQBOT Host process/service:
1. It owns the CSD database, IdentityKeyProvider, AttestationSigner, AttestationVerifier/keyring and trust anchor.
2. It exposes a narrow local IPC request interface to the DSH/SurfCore bridge. The bridge receives no CSD path/handle, key bytes, signer handle or generic execution capability.
3. It resolves adapter ID/version/platform/operation/dispatch key/capability from a Host-owned immutable allowlist. Caller-supplied manifests or operation names are requests, not authority.
4. It creates host request identity and launches the isolated Worker itself.
5. It binds the response to the exact host request, adapter/version, operation, platform, requested target and allowed modalities before attestation.
6. It treats all worker evidence fields as untrusted. It discards worker-generated event IDs, observation IDs, nonce/key/signature fields and unapproved metadata; recomputes content digest; transforms every raw account/context/actor/parent/external/source/artifact reference with purpose-separated Host HMAC keys; and generates all CSD event envelope identity/time/source/correlation fields itself.
7. It creates a fresh CSPRNG nonce, signs the canonical v3 envelope with Ed25519, then calls the only CSD v3 ingestion capability.
8. CSD independently verifies schema, key purpose/version, canonical bytes, nonce uniqueness and signature before durable insertion or projection changes.

The local IPC protocol is still an open design gate: specify peer authentication, named-pipe/socket ACL, message bounds, request replay protection, caller authorization and shutdown behavior. A same-user ACL by itself is not proof of the intended caller process.

### 28.4 Exact trust semantics
A valid Host signature establishes: “the configured trusted Host accepted and attested these normalized bytes under this key version.” It does not establish that source text is truthful, the source account is authentic, a claimed actor is the real human, or a Worker extraction is complete. Those remain evidence-quality questions handled by provenance, coverage and later cognitive evaluation.

Legacy v1/v2 observations remain explicitly unattested. Never migrate/upgrade them by signing their old contents after the fact, and never treat legacy raw provenance fields as authenticated identity.

### 28.5 Required regression and integration matrix
Before v3 is considered complete, tests must prove:
- worker cannot access key providers, signer, CSD path/handle, keyring or inherited credential handles;
- caller-supplied adapter/operation/platform/dispatch key cannot expand Host allowlist;
- wrong platform/target/request ID/adapter version/modality is rejected before signing;
- worker-supplied event ID, observation ID, nonce, key ID, signature, source label and result metadata cannot influence authoritative Host fields;
- raw refs are absent from v3 payload, event envelope, logs, diagnostics and model/reviewer projection; purpose-separated HMAC outputs cannot be confused across account/actor/context/resource domains;
- content digest is recomputed by Host; content remains explicitly untrusted;
- CSD public submit rejects v3 while dedicated Host append verifies signature before write;
- direct read, duplicate acknowledgement and Recovery all use the same verifier; Recovery performs no signing or external side effect;
- nonce uniqueness is enforced transactionally across event IDs; exact same signed envelope retry is idempotent; same nonce with changed bytes fails;
- backup/restore with historical public keys validates all v3 events; missing keys fail closed;
- end-to-end test uses the actual dedicated Host process, Windows AppContainer worker and CSD database, not only mocked in-process objects.

No implementation or tests are claimed by this contract. Existing §20–21 nonce, verifier and key custody requirements remain in force.


## 29. Dedicated Host local IPC contract — design gate (2026-11-29)

The dedicated QQBOT Host process proposed in §28 needs a narrow local request boundary. This section intentionally does not introduce a general-purpose RPC system.

### 29.1 Trust model
- Treat every DSH/SurfCore IPC message as untrusted input, including messages from the same Windows user.
- DSH/SurfCore is a bridge/caller, not an authority for adapter identity, capabilities, target permissions, CSD state or signing.
- The Host owns authorization policy, platform adapter bindings, Worker launch, identity pseudonymization, attestation and CSD persistence.
- The worker remains a separate lower-trust process. Neither the IPC caller nor worker receives Host key material or a CSD handle/path.

### 29.2 Allowed request surface
Expose only a bounded observation request with a small typed schema, conceptually:
- platform enum from the Host allowlist;
- target reference in a platform-specific validated form;
- requested read-only modality enum(s);
- bounded observation window/page parameters;
- optional caller correlation token that has no authority.

The Host selects adapter ID/version, operation, dispatch key, Worker runtime, permissions and time/size limits from its own immutable policy. Reject caller-supplied adapter manifests, arbitrary operation/dispatch keys, module names, executable paths, arbitrary URLs, filesystem paths, SQL, CSD event IDs, key IDs, nonces, signatures and capability declarations.

The IPC API must not expose arbitrary command execution, general-purpose fetch/proxy, direct CSD reads/writes, signer/verifier operations, or side-effect capabilities. Future presentation/posting actions require a separate authorization contract and cannot be smuggled through observation IPC.

### 29.3 Windows transport and caller identity
- Windows named-pipe ACL restricted to the intended interactive user/session and remote clients rejected are baseline transport controls.
- The Host should inspect client PID and process token (user SID, session, integrity level) and verify executable identity/signature/hash where a stable trusted binary can be established.
- A same-user ACL alone does not distinguish one plugin from another inside the DSH process. Server-side platform/target scope authorization is therefore mandatory even when peer process checks pass.
- Never pass a shared IPC secret through DSH environment variables or a location readable by in-process extensions.
- A dedicated minimal bridge process can improve attribution only if its binary integrity and launch chain are verified. The existing SurfCore QQ bridge must not be assumed suitable: the pinned-source audit found it inherits the DSH parent environment and it is not QQBOT's isolated Worker.
- For non-Windows development/test, use a local-only transport with equivalent owner-only permissions and explicit peer validation; this does not relax Windows production requirements.

### 29.4 Authorization and abuse controls
- Host-owned per-platform scope grants define which accounts/channels/resources can be observed. A caller cannot widen them by changing request fields.
- Apply strict message-size, timeout, concurrency and per-scope rate limits.
- Host generates request IDs and worker protocol identity. Caller-provided correlation values are untrusted and must not become event IDs, nonce inputs, key derivation inputs or authorization tokens.
- Reject replayed or malformed request envelopes according to a documented request lifecycle. Attestation nonce uniqueness remains a separate CSD append invariant under §20.4.
- Return only bounded status and non-sensitive result summaries to the bridge. Do not return raw CSD identifiers, key metadata, pseudonym maps, signing results or database locations.

### 29.5 Open gates before implementation
1. Confirm the actual DSH/SurfCore process identity and whether a minimal bridge binary can be pinned; do not assume the extension process is distinguishable from other in-process extensions.
2. Define user-visible scope consent and revocation for QQ accounts, Bilibili targets and observation modalities.
3. Select named-pipe creation flags, DACL, remote-client rejection, client PID/token checks and message framing; test unauthorized same-user process and cross-session access.
4. Specify request replay/idempotency and Host shutdown/restart behavior.
5. Build an end-to-end Host→Worker→pseudonymize→sign→CSD test before claiming production integration.

No IPC implementation, scope UI, source/test change or runtime test is claimed. This contract is a narrow pre-implementation gate, not a request to expand into a generic RPC framework.


## 30. Independent Host process and Windows deployment prerequisite audit — 2026-11-29

### 30.1 Audited repository/package facts

Audited the live feature tree at documentation HEAD `6dc19ce11dbd9e56990de66de47b8b2877808ceb` (169 tracked paths; source/test checkpoint remains `3b30c13f63673764c627a56741ddbe41fa0b2042`, verified by Run #828).

- Repository root contains only `README.md`; there is no `pyproject.toml`, `setup.py`, `setup.cfg`, requirements/lock file, Python console-script declaration, Host `__main__`, installer, Windows service manifest, service-control wrapper configuration, or Host deployment script.
- The workflow runs modules directly from the checkout with Python 3.12 and `unittest`; it does not install a distributable QQBOT package or a production Host.
- `adapters/worker_backends/runtime_bundle_builder.py` builds the pinned offline CPython 3.12 **Worker** bundle. Its manifest and staged source set are Worker-specific; it is not a Host application package and does not provision a service, CSD database or keys.
- The source tree has no IdentityKeyProvider, identity-key store, Ed25519 signer/verifier, Host composition root, named-pipe server, production WorkerExecutor, or CSD v3 attested-ingestion implementation.
- Existing Windows launch modules are low-level primitives. They do not amount to a Windows service or a complete application lifecycle.

### 30.2 Actual DSH / SurfCore process ownership

The pinned-source audit in §24 remains the relevant integration evidence:

- DSH loads the SurfCore plugin in the DSH plugin process. SurfCore's ExtensionHost dynamically imports enabled extensions and calls their activation functions in that same process; this is not an OS process boundary.
- SurfCore's QQ bridge is a separate Node child process, but its launcher inherits the parent `process.env` and does not apply QQBOT's AppContainer/Job Object/explicit-handle policy.
- The QQ bridge is not the QQBOT WorkerExecutor and does not own CSD or Host keys. No source call site composes SurfCore, a concrete WorkerExecutor, Host identity services and CSD v3 ingestion.
- Therefore neither a SurfCore extension nor the existing QQ bridge is an acceptable location for the Host signer or identity secrets. Treat all DSH/SurfCore IPC input as untrusted.

### 30.3 Recommended minimum production process shape

The smallest production trust boundary is **one dedicated QQBOT Windows service process**, not a general RPC platform and not another extension loaded into DSH:

1. Run under a dedicated low-privilege service identity (not LocalSystem/Administrator by default); protect the service executable/config, key material and CSD directory with service-identity/service-SID ACLs.
2. The service owns the only authoritative CSD database connection and all CSD reads/writes, IdentityKeyProvider, Ed25519 signing capability, pinned public-key verification registry, Host policy, and Worker lifecycle.
3. DSH/SurfCore is only a local caller/bridge. Expose one bounded observation request over a local Windows named pipe. Reject remote clients; inspect client PID, token SID, session and integrity level; enforce Host-owned platform/target scope regardless of peer identity. Do not expose generic command execution, direct CSD operations, signer calls, arbitrary URLs/paths or caller-selected adapter/dispatch identifiers.
4. The service selects the adapter manifest, operation, dispatch key, runtime bundle, permissions and limits from its own allowlist; creates Host request identity; launches the Worker; validates the response; pseudonymizes; signs; and invokes the dedicated CSD v3 append capability.
5. Worker receives neither key material nor CSD path/handle/IPC endpoint. DSH/SurfCore receives neither key material nor CSD path/handle. The CSD database and its WAL/SHM sidecars live in a service-owned directory, inaccessible to the bridge and Worker.

A same-user interactive Host process is useful only as a development harness. It is not the production secret boundary: extensions execute in the DSH process with that user's ambient rights, so a same-user process or same-user DPAPI secret is not a robust barrier against compromised in-process extension code. A console/developer mode must use test keys and a disposable database and must never silently load production keys.

### 30.4 Windows service versus user-session process

- **Production recommendation: Windows service.** It survives logoff, has a distinct service identity/ACL boundary, can own the database lifecycle and restart/recovery policy, and can expose a named pipe without requiring an interactive desktop. It must not depend on UI automation or a logged-in desktop.
- **User-session process:** simpler to debug and integrate with interactive applications, but shares the DSH user's security principal if launched normally. It must not be treated as a key-custody boundary. A separate user account would introduce profile, credential and session-management complexity and still needs explicit IPC authorization.
- The service needs no GUI. If future UX needs a tray/UI process, that process is a client only and receives no key or CSD file access.
- The exact Windows service wrapper/API is not selected. Before choosing pywin32, a service wrapper, or a native SCM host, compare deployment/update complexity and verify service stop, restart, profile loading, named-pipe ACL and crash recovery on Windows 11. Do not add an unpinned service dependency speculatively.

### 30.5 Host-only identity key creation, storage, rotation and recovery

- First-time provisioning is an explicit installation/setup action executed under the Host service identity. Generate independent random key material using the OS CSPRNG: a 256-bit identity HMAC key and a separate Ed25519 signing keypair. Never generate replacement production keys automatically during service startup.
- Keep identity HMAC and Ed25519 private signing material in an OS-protected secret store with restrictive service-identity ACLs. DPAPI/Windows Credential Manager remain candidates, not selected/verified implementations. Test the chosen mechanism under the actual service identity, including profile availability, ACLs, restart, upgrade and restore. Do not put plaintext keys in SQLite, repository config, environment variables, Worker bundles, DSH/SurfCore state or logs.
- Persist non-secret key IDs, positive versions, algorithms, purposes and lifecycle status in a Host-controlled registry. Anchor the CSD verification public-key registry outside the mutable event database; the CSD verifier receives public keys only.
- Stage 1A pins one active identity-key ID/version. Missing/corrupt/unavailable active key means stop ingestion and fail closed; never fall back to raw IDs or silently create a new key. Historical identity HMAC keys must remain available for snapshot-scoped alias reconstruction while any durable event or review history depends on them.
- Attestation signing-key rotation is explicit: new events use the newly provisioned private key; every historical public key remains available to direct reads and Recovery for as long as events reference it. Missing historical public key means fail closed, not skip verification.
- Back up the database and the complete required key-version set as one logical recovery set. Use SQLite online backup or a coordinated quiesced backup that accounts for WAL; protect recovery exports separately. Restore into an isolated location, verify the trust anchor and all historical signatures, then permit service startup. Identity-key rotation is a planned alias migration, never routine startup housekeeping.

### 30.6 Implementation order and explicit non-goals

1. Add a minimal installable Python package and pinned runtime/dependency manifest; keep current source-tree test execution working.
2. Implement Host bootstrap/config validation and a service lifecycle shell with no production key generation on ordinary startup.
3. Implement and test service-identity key provisioning/storage/retrieval and a trust-anchored public-key registry.
4. Implement the single typed named-pipe observation request, caller checks, Host-owned scope authorization and bounded lifecycle.
5. Implement the concrete WorkerExecutor/application composition and exclusive CSD ownership.
6. Implement v3 pseudonymization/signing/append and Recovery verification; only then add live reviewer snapshot aliases and DTO privacy redesign.
7. Run Windows end-to-end tests under the actual service identity; mocked/in-process tests alone cannot establish the process boundary.

Do not start a generic RPC framework, do not put Host secrets in DSH/SurfCore, and do not connect the remote cross-episode reviewer provider before the complete privacy boundary and recursive leak/unlinkability tests pass. This audit is static: no service was installed or launched, no local DSH process was inspected live, and no code or tests were changed or executed.


## 31. Initial Python package metadata — 2026-11-29

- Added root `pyproject.toml`: setuptools build backend, distribution `qqbot-individual` version `0.1.0`, CPython `>=3.12,<3.13`, packages discovered from the existing `adapters*` and `core*` namespaces, tests excluded, no declared third-party runtime dependencies.
- This is a packaging baseline only. It does not add a `qqbot-host` command, Host composition root, Windows Service, key provider, CSD ownership enforcement or IPC server.
- The TOML was parsed and key metadata assertions passed locally with Python 3.13.5 `tomllib`. A separate temporary fixture (not the QQBOT source tree) passed a setuptools wheel-build smoke test with `--ignore-requires-python`; a normal wheel attempt correctly rejected Python 3.13 against the declared 3.12-only range. No QQBOT wheel build/install, Python 3.12 runtime verification, unit tests or hosted CI run was performed.
- README now states the above limitations to prevent package metadata from being mistaken for a deployable Host.
- Next decision gate: compare (a) direct Windows Service Control Manager integration, (b) pywin32 service hosting, and (c) a pinned external service wrapper. Compare service SID and account configuration, DPAPI/profile availability, service stop/restart and crash recovery, Python 3.12 compatibility, binary/dependency pinning, installation/update/uninstall and operational complexity. Select only after this review; do not add a service dependency speculatively.

## 32. Windows Host service lifecycle selection — 2026-11-29

### 32.1 Compared options

**A. Direct Windows Service Control Manager (SCM) integration via Python `ctypes` — selected for the first implementation slice**

- Uses Windows APIs directly from the existing standard-library-only runtime. The repository already uses `ctypes` for its Windows AppContainer/Job Object/pipe primitives.
- Avoids adding a Python native-extension dependency or an external wrapper executable to the trusted Host installation.
- The service entrypoint can use `StartServiceCtrlDispatcherW`, `RegisterServiceCtrlHandlerExW`, `SetServiceStatus`, and a waitable stop event. Installation/registration can be a separate elevated `sc.exe`-based installer step; ordinary service startup must not self-install or change ACLs.
- More lifecycle code is owned by QQBOT, so the service state machine, stop handling, error mapping and native handle cleanup require explicit tests. This is not a shortcut: fake API tests plus Windows 11 service integration are required before production use.

**B. pywin32 service hosting — not selected for the initial Host**

- pywin32 currently publishes CPython 3.12 Windows wheels (including win_amd64) and supports Windows service hosting.
- Its own installation guidance says service deployments generally need a global install and careful DLL visibility for the service account; the post-install step can make machine-wide changes when elevated. This is undesirable for a self-contained Host package and creates additional deployment/upgrade coupling.
- Reconsider only if the direct SCM implementation proves disproportionately complex or fragile. If adopted, pin an exact wheel/version and test the actual service identity and DLL loading; never install it globally on the user's machine as an exploratory step.

**C. WinSW external wrapper — not selected for the initial Host**

- WinSW exposes install/start/stop/restart/status and service-account configuration, but introduces a separately versioned executable, XML configuration, binary pin/hash/signature verification and coordinated upgrades.
- Official WinSW material currently distinguishes stable 2.x releases from the 3.x development/pre-release line. The current 2.14.1 release exists, but wrapper adoption would still add a binary supply-chain and deployment surface.
- Its documented service-account configuration covers LocalService/NetworkService and explicit user accounts; virtual-account handling should not be assumed without testing. Keep it as a fallback if SCM service plumbing becomes a maintenance burden.

### 32.2 Initial service identity decision

Use a dedicated virtual service account named `NT SERVICE\\QQBOTHost` for the service whose SCM name is `QQBOTHost`, with a service-specific SID and narrowly scoped ACLs. Do not run as LocalSystem, Administrator, or the interactive user's account. Virtual accounts are OS-managed and require no service-account password. The installer must explicitly configure the service SID type and verify the resulting token and ACL access on Windows 11 before deployment.

The initial design target is a service-specific SID with the least privilege needed to read the installed runtime and write only the Host-owned data/key directories. Whether to enable the restricted service-SID mode (rather than unrestricted service SID membership) is **not yet decided**; it can restrict unrelated resource access and must be validated against Python runtime loading, DPAPI, SQLite and named-pipe behavior.

### 32.3 DPAPI and secret-store implications

Use user-scope DPAPI under the dedicated service identity as the leading candidate, not machine-scope DPAPI. Keep the encrypted key blob in a directory ACL'd to the service SID and installer/admin maintenance principal. Do not treat DPAPI encryption alone as the access-control boundary. Before adopting it, verify that the actual virtual service account has a usable profile and can decrypt its own provisioned blob after service stop/start and machine reboot. If profile availability or backup/restore behavior is unsuitable, stop and evaluate an alternative OS-protected store; do not fall back to plaintext or machine-scope DPAPI.

### 32.4 Named-pipe requirements retained

- Create the pipe with an explicit security descriptor; never rely on the default descriptor, which may grant broad read access.
- Reject remote clients explicitly and validate the connected client PID, token SID, session ID and process identity before parsing an observation request.
- Check every `ImpersonateNamedPipeClient` result and always revert impersonation; failure to impersonate must fail closed. Client SID alone is not proof that the client is the expected DSH/SurfCore instance because other same-user processes may share it.
- Do not perform privileged Host work under an unvalidated caller context. Keep the Host's own service token for controlled resource access only after the request is authorized.
- The request remains one typed, bounded observation operation; no generic RPC, signer, arbitrary path, SQL or adapter-dispatch API.

### 32.5 Implementation gate — initial shell added in §33

The initial SCM lifecycle shell, status transitions, STOP/SHUTDOWN/INTERROGATE handling, fakeable native API boundary, and native stop-event cleanup have been added in `qqbot_host/windows_service.py`; six focused cases are present in `tests/test_windows_service.py`. A temporary local mirror passed six fake-API cases, but the committed test module has not yet been executed from a full checkout. No real Windows SCM or callback ABI validation has occurred. The 20-second STOP_PENDING wait hint is not a hard timeout; the future Host body must enforce bounded shutdown. CSD, Worker, keys, installer and Named Pipe remain unconnected. Windows 11 service identity/ACL/DPAPI integration remains mandatory.

### 32.6 Evidence and limitations

External references reviewed:
- Microsoft service account security context and service account profile behavior: https://learn.microsoft.com/en-us/windows/win32/services/service-user-accounts
- Virtual service accounts: https://learn.microsoft.com/en-us/windows/security/identity-protection/access-control/service-accounts
- Service SID semantics: https://learn.microsoft.com/en-us/windows/desktop/api/winsvc/ns-winsvc-service_sid_info
- Named-pipe security descriptors: https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights
- Named-pipe client PID: https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getnamedpipeclientprocessid
- Client impersonation failure behavior: https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-impersonatenamedpipeclient
- DPAPI user/machine protection behavior: https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata
- pywin32 service deployment guidance: https://pypi.org/project/pywin32/
- WinSW releases and CLI/configuration: https://github.com/winsw/winsw/releases and https://winsw.github.io/documentation/v3/docs/cli-commands/

This is a source/documentation-based selection, not a Windows runtime verification. No service was installed or started; no ACL, virtual account, DPAPI profile, named pipe or shutdown behavior was tested on the user's Windows machine.


## 33. Minimal Windows SCM lifecycle shell — 2026-11-29

- Added `qqbot_host/windows_service.py` using standard-library `ctypes` bindings for the SCM dispatcher, extended control handler, service status publication, manual-reset stop event and handle cleanup.
- Service-body contract: initialize all required dependencies; call `mark_running` only after ready; then wait for the stop signal and close owned resources before returning. Premature return before `mark_running` and exceptions map to a service-specific failure status.
- STOP and SHUTDOWN are accepted only after RUNNING; INTERROGATE republishes the current status; unknown controls return `ERROR_CALL_NOT_IMPLEMENTED`. The stop event is signaled before STOP_PENDING publication while holding a re-entrant state lock, preventing the body from publishing STOPPED ahead of STOP_PENDING.
- Added six fake-SCM tests in `tests/test_windows_service.py`. A temporary local harness mirroring the lifecycle logic passed six cases on Python 3.13.5. The committed test module was not executed against a complete repository checkout; this is not CI verification.
- The 20-second STOP_PENDING wait hint is not an enforced timeout. The future Host body must implement bounded shutdown and checkpoint updates as needed.
- No real Windows SCM/native callback ABI, service identity, virtual account, service SID mode, ACL, DPAPI profile, installer, named pipe, CSD connection, Worker launch or key provider was implemented or tested. No production Host composition root or CLI exists.
- Existing workflow path filters were not changed and no hosted Actions run was triggered; these new test/source paths are not yet CI-covered.
- Next: review failure/cleanup edge cases and execute the committed tests under Python 3.12 in a full checkout. Only then add Windows-specific CI and validate install/start/stop/restart, service identity and ACL behavior on Windows 11 before connecting any privileged resource.

### 33.1 Unexpected service-body exit hardening — 2026-11-29

Static review of the initial shell found that a body could call `mark_running()` and then return without receiving a STOP/SHUTDOWN request. The wrapper previously reported a normal SERVICE_STOPPED state, masking an unexpected Host exit.

The wrapper now requires a recorded stop request before treating a post-RUNNING body return as normal. Otherwise it publishes a service-specific failure status. The same follow-up validates finite wait timeouts and safely clamps oversized finite values before Win32 conversion. A subsequent review caught that very large Python integers must be clamped without first converting them to float; the code now limits finiteness checks to float inputs and clamps large integers safely.

Initial code commit: `4ec65483e44d846d536c31b2718b18b37f3104ef`. Unexpected-exit regression commit: `01bd1d80e872959cc1f9bf6adc74b083e8a7a1a1`. Timeout-bound code commit: `4e00dcf985fe1cd12ca2ffc4b3d92662d30c2df6`. Timeout regression commit: `cead268b23175d56d5531b850239fbd1e185d5ef`.

The committed regression has not been executed in a complete CPython 3.12 checkout. No CI or native Windows SCM validation is claimed. The shell still has no periodic stop-progress/checkpoint callback; the future Host composition must expose real shutdown progress and bounded resource cleanup before relying on the 20-second wait hint. Do not simulate progress with a timer or background heartbeat.

### 33.2 SCM failure-path and status-publication hardening — 2026-11-29

A second static review of the SCM shell found that its shared in-memory SERVICE_STATUS was mutated before `SetServiceStatus` returned success. That allowed an INTERROGATE request to re-publish a state that SCM had rejected. Status publication now uses a temporary candidate structure; the in-memory status snapshot and state transition are committed only after a successful API result. The initial interrogation snapshot is initialized to SERVICE_START_PENDING, which is the SCM state before ServiceMain's first report.

Dispatcher startup failure is now preserved as the primary exception if stop-event cleanup fails; the cleanup error is chained as its cause. The success path also suppresses a duplicate final-close error only when a service/body/callback failure has already been captured, so cleanup cannot mask the primary service failure.

Fake-API tests now cover event creation failure, handler registration failure, failed RUNNING status publication and interrogation consistency, failed STOP_PENDING publication, repeated STOP idempotence, dispatcher failure plus CloseHandle failure, service-body failure plus CloseHandle failure, and retry after a failed CloseHandle. Source commits: `31bcec1d21cd8163023c6d51f6a7b8fc8944df3e`, `ebceda2b276611ecc8af3796fefe7689ecc54e90`, `87e26c0d62935c46b7668d0f4cec94ccf6cb3f22`. Test commits: `6f73550388ab44ba59228c0c1667668b29a357c6`, `b02e23eb228a3f1431b45470fdb76fc99dda4496`, `e072859bf951e14fb08da1d2585996495fafd152`, `b85cd7bf8f7a205f03ac358e93de78cdc60e81b8`, `e541c054ada32b3b63c4a5871b6f3bf9a06a213e`.

These tests have not been executed in a full CPython 3.12 checkout, and no native Windows SCM/ABI run has occurred. No Actions run was triggered. The workflow still excludes the Host package and its focused test. Native validation remains mandatory before production use, especially callback ABI/structure layout, event-signal failure behavior, bounded stop progress, virtual service identity, ACL and DPAPI.


#### 33.2.1 Stop-signal failure limitation

A regression now covers the handler returning `ERROR_GEN_FAILURE` when stop-signal `set()` fails, and verifies that a service body which independently returns is eventually reported as failed (test commit `e5dac37c512e47380d877bea411aa43d9dbc4456`). This is not proof that an indefinitely blocked `StopSignal.wait(None)` can recover after the signal primitive itself fails. In that case the service may remain in RUNNING because no wake-up was delivered. Before production use, reconsider using a process-local `threading.Event` (the SCM callback and service body run in the same Python process) or define and test an explicit bounded fallback. Do not treat ERROR_GEN_FAILURE alone as a complete shutdown mechanism.


### 33.3 Stop notification uses process-local threading.Event — 2026-11-29

The SCM callback and service body run in the same Python process, so a Win32 kernel event was unnecessary. The stop signal is now a `threading.Event`; the SCM wrapper no longer binds Kernel32 CreateEvent/SetEvent/WaitForSingleObject/CloseHandle. This removes native event handle ownership and the failure mode where SetEvent could fail while the service body remains blocked indefinitely on that event.

The focused fake-SCM suite was rewritten around the new boundary and now includes a cross-thread waiter test proving that the control callback wakes a waiting service-body thread. Source commits: `1a85ebe901fee8dd8b9b3ea7429b8a230cfe2d57`, `8fb307c09f49a420b652d07bfc0c4333175780b0`; test commit: `b6407156779ad19b40993f561cbf5b7f2c54a030`.

The 14 focused tests have not yet been executed in a complete CPython 3.12 checkout. No native Windows SCM/ABI test or hosted CI run has occurred. This simplifies only the in-process stop notification; it does not validate SCM callback ABI, service identity, ACL, DPAPI, or production Host composition.



### 33.4 SCM stop callback/body-exit serialization

The SCM control callback and service body run on different threads. The callback sets the in-process stop signal and then publishes `stop_requested` plus `SERVICE_STOP_PENDING`. Waking the body before those fields are committed creates an intermediate state in which the body may return and incorrectly classify the exit as unexpected.

The service-main wrapper MUST inspect `running_marked` and `stop_requested` while holding the same lifecycle lock used by the control callback. This makes the body wait for the callback to finish publishing its stop transition before deciding whether its return was requested. A STOP that arrives only after the body has already returned remains an unexpected exit. The focused regression must exercise a callback thread distinct from the service-body thread; fake synchronous callback invocation alone does not cover this race.

This is a lifecycle-shell hardening only. It does not validate the native Windows callback ABI, SCM scheduling, service installation, service identity, ACLs, DPAPI, or production Host composition.


### 33.5 Callback failure recording and terminal status

The SCM control callback and service-main finalizer share the `callback_errors` collection. Recording callback exceptions outside the lifecycle lock permits a woken service body to race ahead and compute a successful terminal status before a failed `SERVICE_STOP_PENDING` publication is recorded.

The complete control-handler decision and its exception recording MUST occur while holding the lifecycle lock. The service-main finalizer MUST read `callback_errors` and publish `SERVICE_STOPPED` while holding that same lock. The lock is reentrant because `publish()` also serializes status updates. This ensures a failed STOP_PENDING update is reflected in the terminal service-specific failure status before the callback releases the lock.

A focused regression pauses a failing STOP_PENDING callback after the body wakes and returns, then verifies that SERVICE_STOPPED still reports service-specific failure. This remains fake-API concurrency coverage only; native SCM scheduling and callback ABI require Windows 11 validation.
