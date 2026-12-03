"""Summary + source-text layered memory (owner decision 2026-12-02).

The model's summary is a *retrieval/reading index*, not authoritative content.
Every summary stays bound to the verbatim source text it came from. Ordinary
retrieval reads the summary; the source text is consulted only when an explicit
query cannot be found in any summary (the owner's exact rule).

This is a pure, provider-neutral module. It never writes CSD state, never
changes what is authoritative, and never drops the source text.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class LayeredMemoryError(ValueError):
    """A layered memory record is malformed."""


def _text(value: Any, field: str, maximum: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LayeredMemoryError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise LayeredMemoryError(f"{field} exceeds {maximum} characters")
    return value


@dataclass(frozen=True)
class LayeredMemory:
    memory_id: str
    summary: str
    source_text: str
    source_event_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.memory_id, "memory_id", 256)
        _text(self.summary, "summary")
        _text(self.source_text, "source_text")
        if not isinstance(self.source_event_ids, tuple):
            raise LayeredMemoryError("source_event_ids must be a tuple")

    def payload(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "summary": self.summary,
            "source_text": self.source_text,
            "source_event_ids": list(self.source_event_ids),
        }


def from_memory_record(record: Mapping[str, Any]) -> LayeredMemory:
    """Build a layered view from a stored accepted memory.

    Falls back to `content` as the source text when no explicit source_text is
    present, so legacy records remain readable. The summary, when absent, is
    derived from content (not invented) so retrieval has something to index.
    """
    if not isinstance(record, Mapping):
        raise LayeredMemoryError("memory record must be an object")
    memory_id = _text(record.get("memory_id"), "memory_id", 256)
    content = record.get("content")
    source_text = record.get("source_text")
    if not isinstance(source_text, str) or not source_text.strip():
        source_text = content
    source_text = _text(source_text, "source_text")
    summary = record.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        summary = source_text
    summary = _text(summary, "summary")
    raw_ids = record.get("source_event_ids", ())
    if not isinstance(raw_ids, (list, tuple)):
        raw_ids = ()
    ids = tuple(str(i) for i in raw_ids if isinstance(i, str))
    return LayeredMemory(memory_id, summary, source_text, ids)


def _matches(needle: str, text: str) -> bool:
    return needle.casefold() in text.casefold()


def retrieve_layered(
    query: str,
    memories: Sequence[Mapping[str, Any]],
    *,
    mode: str = "fallback_source",
) -> list[LayeredMemory]:
    """Retrieve layered memories, summary-first with optional source fallback.

    mode='summary'         -> match only summaries.
    mode='fallback_source' -> match summaries; if NO memory matched, retry over
                              verbatim source text (the owner's rule: the source
                              is consulted only when the explicit query cannot
                              be found in any summary).
    mode='both'            -> match either layer in one pass.

    Results keep both layers; callers may display the summary and expand the
    source on demand.
    """
    if not isinstance(query, str) or not query.strip():
        raise LayeredMemoryError("query must be non-empty")
    if mode not in {"summary", "fallback_source", "both"}:
        raise LayeredMemoryError("unsupported retrieval mode")
    layered = [from_memory_record(m) for m in memories]

    summary_hits = [m for m in layered if _matches(query, m.summary)]
    if mode == "summary":
        return summary_hits
    if mode == "both":
        return [m for m in layered if _matches(query, m.summary) or _matches(query, m.source_text)]
    if summary_hits:
        return summary_hits
    return [m for m in layered if _matches(query, m.source_text)]


def verify_binding(memory: LayeredMemory, *, source_event_texts: Sequence[str]) -> None:
    """Verify the source text appears verbatim in one of its cited events.

    A summary may paraphrase; the source text must be real. Fail closed if no
    cited event contains it verbatim.
    """
    if not isinstance(source_event_texts, Sequence) or isinstance(source_event_texts, (str, bytes)):
        raise LayeredMemoryError("source_event_texts must be a sequence")
    if not any(memory.source_text in text for text in source_event_texts):
        raise LayeredMemoryError("source_text is not verbatim in any cited observation")
