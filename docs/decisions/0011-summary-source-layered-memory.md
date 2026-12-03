# ADR 0011 — Summary + Source-Text Layered Memory

- Status: **accepted** (owner decision, 2026-12-02)
- Date: 2026-12-02
- Scope: how a model-produced summary relates to the verbatim source observation
- Depends on: ADR 0003 (evidence grounding), ADR 0010 (intake)

## Context

The intake flow produces a model-written summary. CSD requires every
source_assertion to match the observed text verbatim. A summary is the
model's own words, so it cannot be stored as the authoritative claim without
breaking evidence grounding.

The owner resolved this with a layered design: "the summary can summarise a
conversation so retrieval need not scan the full text, but the summary must
have the original text, which normally does not participate in retrieval."

## Decision

### 1. Two layers, both retained

Every layered memory holds:
- `summary` — model-generated, short, used for fast retrieval and display;
- `source_text` — verbatim observation text, bound to `source_event_ids`.

Neither is discarded. The summary is an index/reading aid, never authoritative
content. The source text remains the audit trail.

### 2. Retrieval rule: summary first, source only on miss

Default mode `fallback_source`:
- match the query against summaries;
- only if **no** summary matches, retry against verbatim source text.

This is the owner's exact rule: "normally the summary is enough, unless
something I explicitly said cannot be found in the summary." Two other modes
exist for explicit callers: `summary` (never fall back) and `both` (match either
layer in one pass).

### 3. Binding is verified

`verify_binding()` requires the source text to appear verbatim inside at least
one cited observation event. A summary may paraphrase; the source may not be
invented. Failure is fail-closed.

### 4. Backward compatibility

Records without an explicit `summary`/`source_text` read their `content` as
both layers, so legacy memories remain usable without migration.

## Consequences

Positive:
- retrieval is fast (summaries) without losing the ability to find an exact
  phrase the user said (source fallback);
- the model's paraphrase can never replace the user's actual words as truth;
- no core storage change required.

Trade-offs:
- storing both layers increases record size;
- a query that matches a summary but not the intended memory will not fall
  back to source (by design -- fallback is only for total misses).

## Scope boundaries

This ADR does not change CSD accept/reject rules, does not wire the runtime
"conversation ended" call site, and does not make summaries authoritative.
