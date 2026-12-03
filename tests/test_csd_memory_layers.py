"""Tests for summary + source-text layered retrieval."""

from __future__ import annotations

import unittest

from core.csd.memory_layers import (
    LayeredMemory,
    LayeredMemoryError,
    from_memory_record,
    retrieve_layered,
    verify_binding,
)


def rec(mid, summary, source):
    return {
        "memory_id": mid, "summary": summary, "source_text": source,
        "source_event_ids": ["e-" + mid],
    }


class LayeredMemoryTests(unittest.TestCase):
    def test_summary_match_returns_with_both_layers(self):
        memories = [rec("m1", "User prefers quiet seats", "我昨天说靠窗的位置太吵了，喜欢安静角落")]
        result = retrieve_layered("quiet", memories)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].summary, "User prefers quiet seats")
        self.assertIn("安静角落", result[0].source_text)

    def test_source_fallback_when_summary_has_no_match(self):
        memories = [rec("m1", "User prefers quiet seats", "我昨天说靠窗太吵，喜欢安静角落")]
        result = retrieve_layered("安静角落", memories)
        self.assertEqual([m.memory_id for m in result], ["m1"])

    def test_source_fallback_returns_all_matching_sources(self):
        memories = [
            rec("m1", "User prefers quiet seats", "原文里有安静角落"),
            rec("m2", "User has a cat", "原文里也有安静角落"),
        ]
        result = retrieve_layered("安静角落", memories)
        # summaries do not match; both source texts do -> fallback returns both
        self.assertEqual(len(result), 2)

    def test_summary_mode_never_falls_back(self):
        memories = [rec("m1", "User prefers quiet seats", "原文里有安静角落")]
        self.assertEqual(retrieve_layered("安静角落", memories, mode="summary"), [])

    def test_both_mode_matches_either_layer(self):
        memories = [
            rec("m1", "quiet seats", "无关原文"),
            rec("m2", "无关摘要", "安静角落"),
        ]
        self.assertEqual(len(retrieve_layered("安静角落", memories, mode="both")), 1)
        self.assertEqual(len(retrieve_layered("quiet", memories, mode="both")), 1)

    def test_legacy_record_falls_back_to_content(self):
        record = {"memory_id": "m1", "content": "只有正文的旧记忆"}
        layered = from_memory_record(record)
        self.assertEqual(layered.summary, "只有正文的旧记忆")
        self.assertEqual(layered.source_text, "只有正文的旧记忆")

    def test_verify_binding_accepts_verbatim(self):
        memory = LayeredMemory("m1", "summary", "我昨天说靠窗太吵", ("e1",))
        verify_binding(memory, source_event_texts=["前缀 我昨天说靠窗太吵 后缀"])

    def test_verify_binding_rejects_invented_source(self):
        memory = LayeredMemory("m1", "summary", "用户从没说过的话", ("e1",))
        with self.assertRaises(LayeredMemoryError):
            verify_binding(memory, source_event_texts=["真实原文"])

    def test_empty_query_rejected(self):
        with self.assertRaises(LayeredMemoryError):
            retrieve_layered("", [rec("m1", "x", "y")])

    def test_bad_mode_rejected(self):
        with self.assertRaises(LayeredMemoryError):
            retrieve_layered("x", [rec("m1", "x", "y")], mode="invented")


if __name__ == "__main__":
    unittest.main()
