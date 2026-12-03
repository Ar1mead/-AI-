"""Tests for the local review panel's non-network pieces."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from qqbot_host.review_queue import ReviewQueue, ReviewQueueError
from qqbot_host.review_ui import DEFAULT_SETTINGS, SettingsStore, _html


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self.temp.name) / "settings.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_defaults(self):
        self.assertEqual(self.store.load(), DEFAULT_SETTINGS)

    def test_save_and_reload(self):
        self.store.save({"max_items": 25, "embedding_model": "test-model"})
        data = self.store.load()
        self.assertEqual(data["max_items"], 25)
        self.assertEqual(data["embedding_model"], "test-model")
        self.assertEqual(data["generation_model"], DEFAULT_SETTINGS["generation_model"])

    def test_rejects_out_of_range(self):
        with self.assertRaises(ReviewQueueError):
            self.store.save({"max_items": 999})
        with self.assertRaises(ReviewQueueError):
            self.store.save({"total_chars": 1})

    def test_corrupt_file_falls_back_to_defaults(self):
        (Path(self.temp.name) / "settings.json").write_text("bad", encoding="utf-8")
        self.assertEqual(self.store.load(), DEFAULT_SETTINGS)


class HtmlTests(unittest.TestCase):
    def test_html_contains_required_features(self):
        html = _html()
        self.assertIn("待处理面板", html)
        self.assertIn("model_format", html)
        self.assertIn("revision_target", html)
        self.assertIn("quote_mismatch", html)
        self.assertIn("ollama_unavailable", html)
        self.assertIn("废弃", html)
        self.assertIn("融入历史记忆", html)
        self.assertIn("存为新记忆", html)
        self.assertIn("手动改", html)
        self.assertIn("/api/items", html)
        self.assertIn("/api/resolve", html)
        self.assertIn("/api/settings", html)

    def test_html_has_pending_red_style(self):
        self.assertIn("item.pending", _html())


class PanelFlowTests(unittest.TestCase):
    def test_panel_reads_resolved_and_pending(self):
        temp = tempfile.TemporaryDirectory()
        try:
            q = ReviewQueue(Path(temp.name) / "q.json")
            q.add(item_id="r1", failure_class="quote_mismatch", content="x",
                  root_cause="quote_mismatch", detail="bad")
            q.add(item_id="r2", failure_class="model_format", content="y",
                  root_cause="format_error", detail="bad")
            q.resolve("r1", resolution="new")
            items = q.list_items()
            by_id = {i.item_id: i for i in items}
            self.assertEqual(by_id["r1"].status, "resolved")
            self.assertEqual(by_id["r2"].status, "pending")
            self.assertEqual(q.counts(), {"total": 2, "pending": 1, "resolved": 1})
        finally:
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
