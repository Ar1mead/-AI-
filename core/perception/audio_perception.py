"""Audio-first perception facts (Stage E) -- honest coverage, no video claims.

Stage E: "Add audio perception before claiming broad video understanding."
This module does NOT decode audio or fetch media. It builds an honest
ObservationCoverage-style description from caller-supplied audio facts, with
the key invariant: audio alone is PARTIAL coverage and must never be presented
as complete video understanding.

All values are caller-supplied; the module never invents coverage or content.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


class AudioPerceptionError(ValueError):
    """Malformed audio perception input."""


@dataclass(frozen=True)
class AudioCoverageFacts:
    """Caller-supplied facts about what audio was actually observed."""

    start_ms: int
    end_ms: int
    extraction_method: str
    transcribed_ranges_ms: tuple[tuple[int, int], ...] = ()
    transcript_available: bool = False

    def __post_init__(self) -> None:
        for name, value in (("start_ms", self.start_ms), ("end_ms", self.end_ms)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise AudioPerceptionError(f"{name} must be a non-negative integer")
        if self.end_ms < self.start_ms:
            raise AudioPerceptionError("end_ms must be >= start_ms")
        if not isinstance(self.extraction_method, str) or not self.extraction_method.strip():
            raise AudioPerceptionError("extraction_method must be non-empty")
        if not isinstance(self.transcript_available, bool):
            raise AudioPerceptionError("transcript_available must be boolean")
        prior_end: int | None = None
        for start, end in self.transcribed_ranges_ms:
            if (not isinstance(start, int) or isinstance(start, bool) or start < 0
                    or not isinstance(end, int) or isinstance(end, bool) or end < start):
                raise AudioPerceptionError("transcribed ranges must be ordered non-negative pairs")
            if start < self.start_ms or end > self.end_ms:
                raise AudioPerceptionError("transcribed range must be inside observed interval")
            if prior_end is not None and start < prior_end:
                raise AudioPerceptionError("transcribed ranges must be sorted and non-overlapping")
            prior_end = end


def build_audio_coverage(facts: AudioCoverageFacts) -> dict[str, Any]:
    """Build an honest, PARTIAL audio coverage description.

    Even with a full transcript, audio never becomes complete video coverage:
    the visual modality is absent, so `complete` is always False and a note
    records that video understanding is not claimed.
    """
    if not isinstance(facts, AudioCoverageFacts):
        raise AudioPerceptionError("facts must be AudioCoverageFacts")

    missing: list[tuple[int, int]] = []
    cursor = facts.start_ms
    for start, end in facts.transcribed_ranges_ms:
        if start > cursor:
            missing.append((cursor, start))
        cursor = end
    if cursor < facts.end_ms:
        missing.append((cursor, facts.end_ms))

    notes = ["audio-only observation; video understanding is not claimed"]
    if not facts.transcript_available:
        notes.append("no transcript available; no textual content is asserted")
    if missing:
        notes.append("audio timeline has untranscribed ranges")

    return {
        "modality": "audio",
        "extraction_method": facts.extraction_method,
        "complete": False,  # audio alone is never complete video understanding
        "start_ms": facts.start_ms,
        "end_ms": facts.end_ms,
        "missing_ranges_ms": tuple(missing),
        "notes": tuple(notes),
        "video_understanding_claimed": False,
        "content_is_untrusted": True,
    }
