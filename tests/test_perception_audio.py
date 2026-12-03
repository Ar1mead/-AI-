"""Tests for honest audio coverage (Stage E)."""

from __future__ import annotations

import unittest

from core.perception import (
    AudioCoverageFacts, AudioPerceptionError, build_audio_coverage,
)


class AudioCoverageTests(unittest.TestCase):
    def test_audio_is_never_complete_video(self):
        facts = AudioCoverageFacts(
            start_ms=0, end_ms=60000, extraction_method="fixture-transcript",
            transcribed_ranges_ms=((0, 60000),), transcript_available=True,
        )
        result = build_audio_coverage(facts)
        self.assertFalse(result["complete"])
        self.assertFalse(result["video_understanding_claimed"])
        self.assertTrue(result["content_is_untrusted"])
        self.assertEqual(result["missing_ranges_ms"], ())

    def test_missing_ranges_computed(self):
        facts = AudioCoverageFacts(
            start_ms=0, end_ms=10000, extraction_method="fixture",
            transcribed_ranges_ms=((2000, 5000),),
        )
        result = build_audio_coverage(facts)
        self.assertEqual(result["missing_ranges_ms"], ((0, 2000), (5000, 10000)))
        self.assertFalse(result["complete"])

    def test_no_transcript_note(self):
        facts = AudioCoverageFacts(0, 1000, "fixture")
        result = build_audio_coverage(facts)
        self.assertTrue(any("no transcript" in n for n in result["notes"]))

    def test_bad_facts_rejected(self):
        with self.assertRaises(AudioPerceptionError):
            AudioCoverageFacts(-1, 1000, "fixture")
        with self.assertRaises(AudioPerceptionError):
            AudioCoverageFacts(0, 1000, "fixture", transcribed_ranges_ms=((2000, 3000),))
        with self.assertRaises(AudioPerceptionError):
            build_audio_coverage("not facts")


if __name__ == "__main__":
    unittest.main()
