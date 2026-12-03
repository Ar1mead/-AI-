"""Tests for replaceable topic classification (ADR 0006)."""

from __future__ import annotations

import unittest

from core.csd.topic_classifier import (
    ALLOWED_TOPICS,
    ExplicitTopicProvider,
    OllamaTopicProvider,
    TopicClassificationError,
    classify_memory_topic,
)


class FakeProvider:
    def __init__(self, result=None, fail=False):
        self.result = result
        self.fail = fail
        self.calls = []

    def classify(self, text):
        self.calls.append(text)
        if self.fail:
            raise TopicClassificationError("provider down")
        return self.result


class TopicClassifierTests(unittest.TestCase):
    def test_allowed_topics_reuse_existing_domains(self):
        self.assertIn("dining_environment", ALLOWED_TOPICS)
        self.assertIn("technical_topics", ALLOWED_TOPICS)
        self.assertNotIn("invented_topic", ALLOWED_TOPICS)

    def test_explicit_valid_topic_wins(self):
        provider = FakeProvider(result="media_preferences")
        result = classify_memory_topic(
            {"topic": "dining_environment", "content": "x"},
            provider=provider, text_builder=lambda m: m.get("content", ""),
        )
        self.assertEqual(result, "dining_environment")
        self.assertEqual(provider.calls, [])

    def test_explicit_invalid_topic_is_rejected(self):
        provider = FakeProvider(result="dining_environment")
        result = classify_memory_topic(
            {"topic": "invented", "content": "x"},
            provider=provider, text_builder=lambda m: m.get("content", ""),
        )
        self.assertIsNone(result)

    def test_no_topic_uses_provider(self):
        provider = FakeProvider(result="dining_environment")
        result = classify_memory_topic(
            {"content": "user likes quiet seats"},
            provider=provider, text_builder=lambda m: m.get("content", ""),
        )
        self.assertEqual(result, "dining_environment")
        self.assertEqual(len(provider.calls), 1)

    def test_provider_failure_propagates(self):
        provider = FakeProvider(fail=True)
        with self.assertRaises(TopicClassificationError):
            classify_memory_topic(
                {"content": "x"}, provider=provider,
                text_builder=lambda m: m.get("content", ""),
            )

    def test_no_text_returns_none_without_calling_provider(self):
        provider = FakeProvider(result="dining_environment")
        result = classify_memory_topic(
            {"content": ""}, provider=provider,
            text_builder=lambda m: m.get("content", ""),
        )
        self.assertIsNone(result)
        self.assertEqual(provider.calls, [])

    def test_explicit_provider_reads_only_explicit(self):
        self.assertIsNone(ExplicitTopicProvider().topic_of({"content": "x"}))
        self.assertEqual(
            ExplicitTopicProvider().topic_of({"topic": "dining_environment"}),
            "dining_environment",
        )

    def test_ollama_provider_validates_config(self):
        with self.assertRaises(TopicClassificationError):
            OllamaTopicProvider(base_url="ftp://bad")
        with self.assertRaises(TopicClassificationError):
            OllamaTopicProvider(model="")

    def test_ollama_provider_rejects_unknown_label(self):
        class Stub(OllamaTopicProvider):
            def _generate(self, prompt):
                return "totally_made_up_topic"
        with self.assertRaises(TopicClassificationError):
            Stub().classify("some memory")

    def test_ollama_provider_accepts_json_string_label(self):
        class Stub(OllamaTopicProvider):
            def _generate(self, prompt):
                return '"dining_environment"'
        self.assertEqual(Stub().classify("some memory"), "dining_environment")

    def test_ollama_provider_none_label(self):
        class Stub(OllamaTopicProvider):
            def _generate(self, prompt):
                return "NONE"
        self.assertIsNone(Stub().classify("some memory"))


if __name__ == "__main__":
    unittest.main()


class TopicGroupingTests(unittest.TestCase):
    def test_auto_classification_groups_memories(self):
        from core.csd.lifecycle_policy import DefaultLifecyclePolicy, group_by_topic

        memories = [
            {"memory_id": "m1", "content": "user likes quiet seats"},
            {"memory_id": "m2", "content": "user prefers window seats"},
        ]
        classifier = FakeProvider(result="dining_environment")
        groups = group_by_topic(
            memories, DefaultLifecyclePolicy(), classifier=classifier
        )
        self.assertEqual(len(groups["dining_environment"]), 2)
        self.assertEqual(len(classifier.calls), 2)

    def test_explicit_topic_still_wins_in_grouping(self):
        from core.csd.lifecycle_policy import DefaultLifecyclePolicy, group_by_topic

        memories = [
            {"memory_id": "m1", "content": "x", "topic": "communication_style"},
        ]
        classifier = FakeProvider(result="dining_environment")
        groups = group_by_topic(
            memories, DefaultLifecyclePolicy(), classifier=classifier
        )
        self.assertIn("communication_style", groups)
        self.assertEqual(classifier.calls, [])

    def test_no_classifier_keeps_original_behaviour(self):
        from core.csd.lifecycle_policy import DefaultLifecyclePolicy, group_by_topic

        memories = [{"memory_id": "m1", "content": "x"}]
        groups = group_by_topic(memories, DefaultLifecyclePolicy())
        self.assertIn("", groups)
