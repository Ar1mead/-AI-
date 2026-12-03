# ADR 0010 — Intake Failure Handling and the Operator Review Panel

- Status: **accepted** (owner decision, 2026-12-02)
- Date: 2026-12-02
- Scope: what happens to content whose intake decision fails, and how an operator sees/decides it
- Depends on: ADR 0009 (retry), ADR 0003/0004 (revision/coexistence)
- Does not wire the runtime "conversation ended" call site.

## Context

The owner asked whether anything is "left unhandled after an error". Investigation
found a real gap: a rejected *proposal* leaves a decision record, but an intake
decision that fails twice produces only a `RetryOutcome` return value that no
caller consumes -- the content would be silently dropped.

Failures come in three classes, and the owner specified different handling for
each (rather than one blanket rule).

## Decision

### 1. Per-class failure handling

- **Model output invalid** (format/fields): tell the model what is wrong and
  regenerate; if it still fails, **escalate to the operator**.
- **Revision target wrong/stale** (class `revision_target`): abandon the
  revision and **store as a new memory** instead. The owner's reasoning: the
  original observation text is authoritative; a bad link to an old claim
  should not cost the new content.
- **New claim text does not match source observation** (class `quote_mismatch`):
  after two failed attempts, **escalate to the operator with four choices** --
  discard / merge into an existing memory / store as new / manual edit. The
  owner explicitly wants to decide these, because automatically accepting a
  mismatched quote would let the system present words the user never said.
- **Ollama unavailable**: **prompt the operator to restart Ollama**. No memory
  decision is made while the service is down.

### 2. Platform-neutral pending events + operator panel

- The core-side output of a failure is a standard, platform-neutral **review
  item** (content, failure class, root cause, detail, target refs).
- `qqbot_host/review_queue.py` is a file-backed queue (`ReviewQueue`) with four
  valid resolutions: `discard | merge | new | manual`. Resolution is an
  operator act recorded in the queue -- never an automatic memory write.
- `qqbot_host/review_ui.py` is a **local, standard-library-only** HTTP panel
  bound to loopback (`127.0.0.1`). It shows:
  - statistics (total / pending / resolved);
  - a failure list where **pending failures are highlighted red** and resolved
    ones green;
  - filtering by failure class;
  - the four resolution buttons for each pending item;
  - a settings page (retrieval limits, Ollama URLs / models).
- `scripts/review_panel.py` starts it with one command. No third-party
  dependency, no external network, no auto-start.

### 3. Layering

The panel is an **operator adapter**, not part of the cognitive core. A future
QQ/Bilibili adapter can surface the same review items as chat notifications or
a richer UI without changing the core. This preserves the project's
"replaceable adapters around an independent core" architecture.

## Consequences

Positive:
- no failure is silently dropped -- every class has an explicit destination;
- the risky `quote_mismatch` case always reaches a human before becoming memory;
- the operator sees failures at a glance (red) and can resolve in one click;
- zero new dependencies; works fully offline.

Trade-offs:
- escalation requires the operator to actually open the panel -- there is no
  active push until a platform adapter is connected;
- the panel is intentionally simple (no auth, loopback only) -- it is a local
  operator tool, not a network service.

## Revisit conditions

Reconsider when a platform notification adapter exists, or if the four
resolution choices prove insufficient. Any change to what CSD accepts as
authoritative requires a separate ADR.
