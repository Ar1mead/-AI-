"""Model-produced intake decisions for new conversation content.

Owner's design (2026-12-01): after each conversation, a model summarises what
happened, decides whether it should become a NEW memory or REVISE an existing
one, and rates its importance -- all as *advice*. CSD re-validates everything
before accepting; the model never writes authoritative state.

This module defines the structured decision contract and a replaceable
provider. It produces advice only: no database writes, no proposal submission.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping, Protocol, Sequence
from urllib import error, request


class MemoryIntakeError(ValueError):
    """An intake decision is malformed or out of contract."""


MAX_SUMMARY = 2000
MAX_REASON = 1000
MAX_ID = 200
ACTIONS = frozenset({"new", "revise"})
MAX_RELATED_MEMORIES = 16
MAX_RELATED_TEXT = 500


def related_memory_candidates(
    memories: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Flatten prior-context memory records into revision candidates.

    Real CSD memories have no top-level ``text`` field: grounded memories carry
    ``claims[]`` (each with ``claim_id``/``text``) and legacy memories carry
    ``content``. Reading ``memory["text"]`` (as earlier code did) yields ``""``
    for every real record, so the model never saw prior memory content and
    could only hallucinate revision targets.

    Rules:
    - grounded memories: one candidate per claim, with the real claim text;
    - legacy memories: one candidate with ``claim_id=""`` -- it can be shown as
      context but cannot be a claim-level revision target;
    - non-accepted or malformed records are skipped, never raised: this is
      advisory context, and CSD re-validates any target at decision time.
    Output is bounded to ``MAX_RELATED_MEMORIES`` items / ``MAX_RELATED_TEXT``
    chars each.
    """
    if not isinstance(memories, Sequence) or isinstance(memories, (str, bytes)):
        raise MemoryIntakeError("related memories must be a sequence")
    candidates: list[dict[str, str]] = []
    for memory in memories:
        if not isinstance(memory, Mapping) or memory.get("status", "accepted") != "accepted":
            continue
        memory_id = memory.get("memory_id")
        if not isinstance(memory_id, str) or not memory_id:
            continue
        claims = memory.get("claims")
        if isinstance(claims, list) and claims:
            for claim in claims:
                if not isinstance(claim, Mapping):
                    continue
                claim_id = claim.get("claim_id")
                text = claim.get("text")
                if not isinstance(claim_id, str) or not claim_id:
                    continue
                candidates.append({
                    "memory_id": memory_id,
                    "claim_id": claim_id,
                    "text": text[:MAX_RELATED_TEXT] if isinstance(text, str) else "",
                })
                if len(candidates) >= MAX_RELATED_MEMORIES:
                    return candidates
            continue
        content = memory.get("content")
        if isinstance(content, str) and content.strip():
            candidates.append({
                "memory_id": memory_id,
                "claim_id": "",
                "text": content[:MAX_RELATED_TEXT],
            })
            if len(candidates) >= MAX_RELATED_MEMORIES:
                return candidates
    return candidates


@dataclass(frozen=True)
class MemoryIntakeDecision:
    summary: str
    action: str
    importance: float
    reason: str
    target_memory_id: str | None = None
    target_claim_id: str | None = None

    def payload(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "summary": self.summary,
            "action": self.action,
            "importance": self.importance,
            "reason": self.reason,
        }
        if self.action == "revise":
            result["target_memory_id"] = self.target_memory_id
            result["target_claim_id"] = self.target_claim_id
        return result


def _text(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MemoryIntakeError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise MemoryIntakeError(f"{field} exceeds {maximum} characters")
    return value


def validate_intake_decision(value: Mapping[str, Any]) -> MemoryIntakeDecision:
    """Validate a model-produced decision. Fail closed on anything unexpected."""
    if not isinstance(value, Mapping):
        raise MemoryIntakeError("intake decision must be an object")
    action = value.get("action")
    if action not in ACTIONS:
        raise MemoryIntakeError("action must be new or revise")
    allowed = {"summary", "action", "importance", "reason"}
    if action == "revise":
        allowed = allowed | {"target_memory_id", "target_claim_id"}
    if set(value) != allowed:
        raise MemoryIntakeError("intake decision has missing or unsupported fields")

    summary = _text(value.get("summary"), "summary", MAX_SUMMARY)
    reason = _text(value.get("reason"), "reason", MAX_REASON)
    importance = value.get("importance")
    if (
        not isinstance(importance, (int, float))
        or isinstance(importance, bool)
        or not 0.0 <= float(importance) <= 1.0
    ):
        raise MemoryIntakeError("importance must be a number in [0, 1]")

    target_memory_id = None
    target_claim_id = None
    if action == "revise":
        target_memory_id = _text(
            value.get("target_memory_id"), "target_memory_id", MAX_ID
        )
        target_claim_id = _text(
            value.get("target_claim_id"), "target_claim_id", MAX_ID
        )
    return MemoryIntakeDecision(
        summary=summary,
        action=action,
        importance=float(importance),
        reason=reason,
        target_memory_id=target_memory_id,
        target_claim_id=target_claim_id,
    )


class IntakeProvider(Protocol):
    def decide(
        self,
        conversation_text: str,
        related_memories: Sequence[Mapping[str, Any]],
    ) -> MemoryIntakeDecision: ...


class OllamaIntakeProvider:
    """Generate an intake decision via a local Ollama chat model.

    The model is asked for strict JSON; every field is re-validated locally.
    Model output is advice -- CSD still owns all authoritative decisions.
    """

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "my-gemma",
        timeout_seconds: float = 60.0,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise MemoryIntakeError("base_url must be an http(s) URL")
        if not isinstance(model, str) or not model.strip():
            raise MemoryIntakeError("model must be a non-empty string")
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise MemoryIntakeError("timeout_seconds must be positive")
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
            raise MemoryIntakeError(f"Ollama unavailable: {exc}") from exc
        text = body.get("response") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise MemoryIntakeError("Ollama returned no text")
        return text

    @staticmethod
    def _parse_json_object(text: str) -> Mapping[str, Any]:
        stripped = text.strip()
        if stripped.startswith("```"):
            lines = [ln for ln in stripped.splitlines() if not ln.strip().startswith("```")]
            stripped = "\n".join(lines).strip()
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            raise MemoryIntakeError("model output has no JSON object")
        try:
            value = json.loads(stripped[start:end + 1])
        except ValueError as exc:
            raise MemoryIntakeError("model output is not valid JSON") from exc
        if not isinstance(value, Mapping):
            raise MemoryIntakeError("model output JSON is not an object")
        return value

    def decide(
        self,
        conversation_text: str,
        related_memories: Sequence[Mapping[str, Any]],
        *,
        feedback: str | None = None,
    ) -> MemoryIntakeDecision:
        if not isinstance(conversation_text, str) or not conversation_text.strip():
            raise MemoryIntakeError("conversation_text must be non-empty")
        if feedback is not None and not isinstance(feedback, str):
            raise MemoryIntakeError("feedback must be text or None")
        if not isinstance(related_memories, Sequence) or isinstance(related_memories, (str, bytes)):
            raise MemoryIntakeError("related_memories must be a sequence")
        related = []
        for memory in related_memories[:MAX_RELATED_MEMORIES * 2]:
            if not isinstance(memory, Mapping):
                raise MemoryIntakeError("related memory must be an object")
            if isinstance(memory.get("claims"), list) or (
                "content" in memory and "text" not in memory
            ):
                # A full CSD memory record (grounded or legacy): flatten properly.
                related.extend(related_memory_candidates([memory]))
                continue
            # Already-flat candidate {memory_id, claim_id, text}.
            mid = memory.get("memory_id")
            cid = memory.get("claim_id")
            text = memory.get("text")
            related.append({
                "memory_id": str(mid) if isinstance(mid, str) else "",
                "claim_id": str(cid) if isinstance(cid, str) else "",
                "text": str(text)[:MAX_RELATED_TEXT] if text is not None else "",
            })
        related = related[:MAX_RELATED_MEMORIES]
        prompt = (
            "You are helping decide how to store a memory. Reply with ONLY a JSON object, "
            "no prose. Fields: summary (string), action (\"new\" or \"revise\"), "
            "importance (number 0..1), reason (string). If action is \"revise\", also "
            "include target_memory_id and target_claim_id from the related memories. "
            "Use \"new\" if the content is not a correction of any related memory.\n\n"
            "Related memories (candidate revision targets):\n"
            + json.dumps(related, ensure_ascii=False)
            + "\n\nConversation content:\n" + conversation_text[:4000]
            + ("\n\nPREVIOUS ATTEMPT WAS REJECTED -- CORRECT THIS:\n" + feedback[:2000]
               if feedback else "")
            + "\n\nJSON:"
        )
        raw = self._generate(prompt)
        parsed = self._parse_json_object(raw)
        return validate_intake_decision(parsed)


def intake_decision_to_salience(decision: MemoryIntakeDecision) -> dict[str, Any]:
    """Map an advice decision to the importance signal stored on new memory.

    This is a mapping, not a write: CSD decides whether to store it at all.
    """
    return {
        "importance_weight": decision.importance,
        "intake_reason": decision.reason,
        "intake_summary": decision.summary,
        "intake_action": decision.action,
    }
