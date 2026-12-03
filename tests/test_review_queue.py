"""Tests for the operator review queue."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from qqbot_host.review_queue import (
    ReviewQueue,
    ReviewQueueError,
    VALID_FAILURE_CLASSES,
    VALID_RESOLUTIONS,
)


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.queue = ReviewQueue(Path(self.temp.name) / "review.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_add_and_list_pending(self):
        item = self.queue.add(
            item_id="r1", failure_class="quote_mismatch",
            content="User said X", root_cause="quote_mismatch",
            detail="claimed quote does not match source",
        )
        self.assertEqual(item.status, "pending")
        pending = self.queue.list_items(include_resolved=False)
        self.assertEqual([i.item_id for i in pending], ["r1"])

    def test_counts(self):
        self.queue.add(
            item_id="r1", failure_class="model_format", content="x",
            root_cause="format_error", detail="bad json",
        )
        self.queue.add(
            item_id="r2", failure_class="ollama_unavailable", content="y",
            root_cause="ollama", detail="down",
        )
        self.assertEqual(self.queue.counts(), {"total": 2, "pending": 2, "resolved": 0})

    def test_resolve_records_choice(self):
        self.queue.add(
            item_id="r1", failure_class="revision_target", content="x",
            root_cause="revision_target_missing", detail="stale target",
        )
        resolved = self.queue.resolve(
            "r1", resolution="new", operator_note="store as new memory"
        )
        self.assertEqual(resolved.status, "resolved")
        self.assertEqual(resolved.resolution, "new")
        self.assertIsNotNone(resolved.resolved_at)
        self.assertEqual(self.queue.counts()["pending"], 0)

    def test_resolve_all_four_choices(self):
        for idx, resolution in enumerate(VALID_RESOLUTIONS):
            self.queue.add(
                item_id=f"r{idx}", failure_class="model_format", content="x",
                root_cause="format_error", detail="bad",
            )
            self.queue.resolve(f"r{idx}", resolution=resolution)
        self.assertEqual(self.queue.counts()["resolved"], 4)

    def test_cannot_resolve_twice(self):
        self.queue.add(
            item_id="r1", failure_class="model_format", content="x",
            root_cause="format", detail="bad",
        )
        self.queue.resolve("r1", resolution="discard")
        with self.assertRaises(ReviewQueueError):
            self.queue.resolve("r1", resolution="new")

    def test_duplicate_id_rejected(self):
        kwargs = dict(item_id="r1", failure_class="model_format", content="x",
                      root_cause="format", detail="bad")
        self.queue.add(**kwargs)
        with self.assertRaises(ReviewQueueError):
            self.queue.add(**kwargs)

    def test_invalid_failure_class_rejected(self):
        with self.assertRaises(ReviewQueueError):
            self.queue.add(
                item_id="r1", failure_class="invented", content="x",
                root_cause="x", detail="x",
            )

    def test_invalid_resolution_rejected(self):
        self.queue.add(
            item_id="r1", failure_class="model_format", content="x",
            root_cause="x", detail="x",
        )
        with self.assertRaises(ReviewQueueError):
            self.queue.resolve("r1", resolution="maybe")

    def test_survives_reopen(self):
        self.queue.add(
            item_id="r1", failure_class="quote_mismatch", content="x",
            root_cause="quote_mismatch", detail="bad",
        )
        reopened = ReviewQueue(Path(self.temp.name) / "review.json")
        self.assertEqual(len(reopened.list_items()), 1)

    def test_corrupt_file_fails_closed(self):
        path = Path(self.temp.name) / "review.json"
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(ReviewQueueError):
            self.queue.list_items()

    def test_all_failure_classes_accepted(self):
        for idx, failure in enumerate(VALID_FAILURE_CLASSES):
            self.queue.add(
                item_id=f"r{idx}", failure_class=failure, content="x",
                root_cause="x", detail="x",
            )
        self.assertEqual(self.queue.counts()["total"], len(VALID_FAILURE_CLASSES))


if __name__ == "__main__":
    unittest.main()
