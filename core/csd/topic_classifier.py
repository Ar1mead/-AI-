"""Replaceable topic classification for memories (ADR 0006).

Topic inference needs semantic understanding, so the default implementation
uses the owner's local Ollama model. It is an *advisory* classifier behind a
replaceable protocol: the core never depends on Ollama, and classification
never changes accepted memory content or authority.

The allowed topic set is reused from the project's existing, reviewed domain
whitelist (cross_episode_proposals). The model may only choose one of those
labels; invented topics are rejected (fail closed).
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Protocol, Sequence
from urllib import error, request

from .cross_episode_proposals import AI_INTEREST_DOMAINS, USER_PREFERENCE_DOMAINS


class TopicClassificationError(RuntimeError):
    """Topic classification failed or produced an unusable label."""


ALLOWED_TOPICS: frozenset[str] = frozenset(USER_PREFERENCE_DOMAINS | AI_INTEREST_DOMAINS)


class TopicProvider(Protocol):
    def classify(self, text: str) -> str | None: ...


class ExplicitTopicProvider:
    """Reads an explicit topic tag only; no semantic inference, no dependency."""

    def classify(self, text: str) -> str | None:
        return None

    def topic_of(self, memory: Mapping[str, Any]) -> str | None:
        if not isinstance(memory, Mapping):
            return None
        topic = memory.get("topic")
        if isinstance(topic, str) and topic.strip():
            return topic if topic in ALLOWED_TOPICS else None
        return None


class OllamaTopicProvider:
    """Classify memory text into one of the allowed topics via local Ollama."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "nomic-embed-text",
        timeout_seconds: float = 30.0,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise TopicClassificationError("base_url must be an http(s) URL")
        if not isinstance(model, str) or not model.strip():
            raise TopicClassificationError("model must be a non-empty string")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = float(timeout_seconds)

    def _generate(self, prompt: str) -> str:
        payload = json.dumps(
            {"model": self.model, "prompt": prompt, "stream": False},
            ensure_ascii=False,
        ).encode("utf-8")
        req = request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self.timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except (error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise TopicClassificationError(f"Ollama unavailable: {exc}") from exc
        text = body.get("response") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise TopicClassificationError("Ollama returned no text")
        return text

    def classify(self, text: str) -> str | None:
        if not isinstance(text, str) or not text.strip():
            raise TopicClassificationError("text must be non-empty")
        labels = "\n".join(f"- {t}" for t in sorted(ALLOWED_TOPICS))
        prompt = (
            "Choose exactly ONE topic label for the memory text below. "
            "Reply with only the label, nothing else. If none fits, reply NONE.\n"
            f"Allowed labels:\n{labels}\n\nMemory text:\n{text[:1500]}\n\nLabel:"
        )
        raw = self._generate(prompt).strip()
        # Accept a bare label or a JSON string; reject anything else.
        candidate = raw
        if raw.startswith('"') and raw.endswith('"'):
            try:
                candidate = json.loads(raw)
            except ValueError:
                candidate = raw.strip('"')
        candidate = candidate.strip()
        if candidate == "NONE":
            return None
        if candidate not in ALLOWED_TOPICS:
            raise TopicClassificationError(f"model returned unknown topic: {candidate[:80]!r}")
        return candidate


def classify_memory_topic(
    memory: Mapping[str, Any],
    *,
    provider: TopicProvider,
    text_builder: Any,
) -> str | None:
    """Topic for one memory: explicit tag first, then provider inference.

    Explicit tags win and are validated against the allowed set. If the
    provider fails, the error propagates so the caller can decide whether to
    fall back to the empty group (never silently invent a topic).
    """
    if not isinstance(memory, Mapping):
        raise TopicClassificationError("memory must be an object")
    topic = memory.get("topic")
    if isinstance(topic, str) and topic.strip():
        return topic if topic in ALLOWED_TOPICS else None
    text = text_builder(memory) if callable(text_builder) else ""
    if not isinstance(text, str) or not text.strip():
        return None
    return provider.classify(text)
