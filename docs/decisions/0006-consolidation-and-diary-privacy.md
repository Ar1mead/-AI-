# ADR 0006 — Consolidation, Privacy Inheritance and Diary Isolation

- Status: **accepted** (owner decision, 2026-11-30)
- Date: 2026-11-30
- Scope: memory consolidation, privacy scope of derived memories, diary separation
- Depends on: ADR 0003, 0004, 0005
- Related: [Memory lifecycle and revision contract](../design/memory-lifecycle-and-revision-contract.md)
- Does not decide the erasure duration (see ADR 0007) or diary motivation mechanics.

## Context

Three of the lifecycle contract's open decisions concern how memories are grouped, how privacy propagates, and how the individual's diary is kept apart from ordinary memory. The owner made the following choices, several of which refine or reject the simplistic options offered.

## Decision

### 1. Consolidation = group by topic, keep every original

The owner chose **topic-based grouping with full retention**:

- related memories (e.g. several observations about seating preference) are grouped together so they are not scattered;
- consolidation is *organisational*, not destructive compression: **every original record and claim is retained**, with its provenance;
- a derived summary may be produced as a fast answer, but it never replaces or hides the originals;
- no automatic semantic compression that discards source detail is authorized at this stage.

This matches the design contract's caution ("the first implementation should be deterministic about lineage and avoid automatic semantic compression") while answering that related material should be actively co-located.

### 2. Privacy of derived memories: decided by the AI, with a safe default

The owner declined a hard inheritance rule: "her diary — if she wants to say it, she says it; if not, she doesn't; it's up to the AI." (The owner clarified that "diary" here means the **AI individual's own** diary, not the user's.)

Decision:
- the AI individual decides, at its own discretion, whether a diary-derived statement becomes shareable;
- to avoid accidental leakage, the **technical default** is "as private as the source" (derived memory inherits the source's privacy scope), and the AI may **actively choose** to raise visibility;
- there is no forced "always inherit" rule and no forced "always public" rule. The autonomy sits with the individual; the default is conservative.

### 3. Diary is stored completely separately

The owner chose full isolation:
- AI-authored diary entries are stored in a separate store/namespace from general memory;
- diary text is not automatically extracted into general memory;
- a derived memory may be created from a diary entry only by an explicit act, and remains a separate record from the entry.

## Consequences

Positive:
- related material is easy to review without losing detail;
- privacy respects the individual's autonomy while defaulting safely;
- diary/self-reflection cannot silently leak into public-facing memory.

Trade-offs:
- grouping needs a durable topic/link representation (not implemented here);
- AI-controlled privacy requires the AI to actually make that decision in a later deliberator slice — until then the conservative default applies;
- separate diary storage needs its own retention/privacy policy before any real model is connected.

## Scope boundaries

This ADR does not authorize automatic semantic compression, diary-text auto-extraction, or a real deliberator that exercises the privacy choice. The privacy decision here is a policy statement; enforcement awaits the relevant slices.

## Revisit conditions

Reconsider if the AI's discretionary privacy choice proves unsafe in practice, or if topic grouping creates incoherent groups at scale. Any revisit requires a new ADR.
