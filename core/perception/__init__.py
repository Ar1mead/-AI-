"""Perception fact builders (Stage E).

Read-only, evidence-bound helpers. No media fetch, no tool execution.
"""

from .audio_perception import (
    AudioPerceptionError,
    AudioCoverageFacts,
    build_audio_coverage,
)

__all__ = [
    "AudioPerceptionError",
    "AudioCoverageFacts",
    "build_audio_coverage",
]
