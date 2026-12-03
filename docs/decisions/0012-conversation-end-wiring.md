# ADR 0012 — Conversation-End Orchestration (the "Wire")

- Status: **accepted** (owner decision, 2026-12-02)
- Date: 2026-12-02
- Scope: the single entry point that runs the intake pipeline end to end
- Depends on: ADR 0003/0004 (revision/coexistence), 0009 (retry), 0010 (review panel), 0011 (layers)

## Context

By 2026-12-02 every intake piece existed as a tested module -- observation,
intake decision, retry, CSD proposal/decision, layer storage, failure queue,
operator panel -- but nothing called them together. They were "assembled parts
with no power". The owner chose to wire them before adding more pieces, so the
design could be validated end to end.

## Decision

### 1. One orchestration entry

`qqbot_host/conversation_intake.py::process_conversation_end(store, conversation_text,
source_ref, provider, review_queue, sidecar_path, ...)` runs, in order:

1. persist the verbatim conversation as an observation event (never lost);
2. call the injected model provider for an intake decision (advice only);
3. build a grounded proposal whose claim is the **verbatim** conversation text
   (CSD requires exact spans; the model's summary is never used as a claim);
4. let CSD evaluate via its own authority path;
5. on success, write the summary+source layer to a sidecar bound to memory_id;
6. on failure, retry once with feedback, then enqueue to the operator review
   queue; a bad revision target degrades to a new memory per ADR 0010.

The provider is injectable, so the flow is testable without a live model;
production passes `OllamaIntakeProvider`.

### 2. Layering stays clean

This is a Host/orchestration module. It does not change CSD authority: the
model only proposes, CSD only decides, history is append-only, and no memory is
accepted outside CSD's decision path. The summary lives in a sidecar (ADR 0011),
not in CSD's authoritative claim.

### 3. Evidence-id detail

A grounded claim's evidence `event_id` must be the observation EVENT id, not
the payload's `observation_id` -- CSD resolves evidence by event id. The
orchestration keeps both and passes the event id to the claim builder.

## Consequences

Positive:
- the whole design is now demonstrable in one call; real Ollama end-to-end run
  succeeded (conversation -> accepted memory with verbatim claim + summary
  layer, empty review queue);
- future platform adapters (QQ/Bilibili) only need to call this one entry;
- 6 orchestration tests + 3 earlier edge fix runs passed; full suite 819 OK.

Trade-offs:
- a real "conversation ended" trigger (platform adapter or daemon) is still
  not connected -- the entry can be called manually via `scripts/demo_intake.py`;
- the sidecar layer file is separate from CSD storage, so consumers must read
  both to get summary + source together.

## Revisit conditions

Reconsider when a platform adapter drives this entry automatically, or if
layer storage should move into the CSD projection with its own authority rules.
