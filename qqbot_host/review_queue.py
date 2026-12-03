"""Operator review queue for intake failures that need a human decision.

Architecture: this lives in the Host/operator layer, NOT in the cognitive core.
It is platform-neutral -- a future QQ/Bilibili adapter or a local web UI can
both act on the same queue. The core only produces review items; resolution is
an operator action recorded here, never an automatic memory write.

Failure classes (owner decision 2026-12-02, ADR 0010):
- model_format: model output invalid; regenerate with feedback, escalate on 2nd failure
- revision_target: revision pointed at a wrong/stale old claim -> convert to new memory
- quote_mismatch: new claim text does not match source observation -> escalate with 4 options
- ollama_unavailable: local Ollama down -> prompt operator to restart

Resolution choices: discard | merge | new | manual
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, Sequence


VALID_FAILURE_CLASSES = frozenset({
    "model_format", "revision_target", "quote_mismatch", "ollama_unavailable",
})
VALID_RESOLUTIONS = frozenset({"discard", "merge", "new", "manual"})
STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"


class ReviewQueueError(ValueError):
    """A review queue input or operation is invalid."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _nonempty(value: Any, field: str, maximum: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReviewQueueError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise ReviewQueueError(f"{field} exceeds {maximum} characters")
    return value


@dataclass(frozen=True)
class ReviewItem:
    item_id: str
    created_at: str
    failure_class: str
    content: str
    root_cause: str
    detail: str
    status: str = STATUS_PENDING
    resolution: str | None = None
    operator_note: str = ""
    resolved_at: str | None = None
    target_memory_id: str | None = None
    target_claim_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(value: Mapping[str, Any]) -> "ReviewItem":
        if not isinstance(value, Mapping):
            raise ReviewQueueError("review item must be an object")
        known = {f for f in ReviewItem.__dataclass_fields__}
        if not set(value).issubset(known):
            raise ReviewQueueError("review item contains unsupported fields")
        item = ReviewItem(
            item_id=str(value.get("item_id", "")),
            created_at=str(value.get("created_at", "")),
            failure_class=str(value.get("failure_class", "")),
            content=str(value.get("content", "")),
            root_cause=str(value.get("root_cause", "")),
            detail=str(value.get("detail", "")),
            status=str(value.get("status", STATUS_PENDING)),
            resolution=value.get("resolution"),
            operator_note=str(value.get("operator_note", "")),
            resolved_at=value.get("resolved_at"),
            target_memory_id=value.get("target_memory_id"),
            target_claim_id=value.get("target_claim_id"),
        )
        item.validate()
        return item

    def validate(self) -> None:
        if not self.item_id.strip():
            raise ReviewQueueError("item_id must be non-empty")
        if self.failure_class not in VALID_FAILURE_CLASSES:
            raise ReviewQueueError("unsupported failure_class")
        if self.status not in {STATUS_PENDING, STATUS_RESOLVED}:
            raise ReviewQueueError("unsupported status")
        if self.resolution is not None and self.resolution not in VALID_RESOLUTIONS:
            raise ReviewQueueError("unsupported resolution")


class ReviewQueue:
    """File-backed review queue. All mutations are atomic file writes."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ReviewQueueError(f"review queue is unreadable: {exc}") from exc
        if not isinstance(data, Mapping) or "items" not in data:
            raise ReviewQueueError("review queue has invalid schema")
        items = data["items"]
        if not isinstance(items, list):
            raise ReviewQueueError("review queue items must be a list")
        return items

    def _save(self, items: Sequence[Mapping[str, Any]]) -> None:
        payload = {
            "schema_version": 1,
            "items": [dict(i) for i in items],
        }
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    def add(
        self,
        *,
        item_id: str,
        failure_class: str,
        content: str,
        root_cause: str,
        detail: str,
        target_memory_id: str | None = None,
        target_claim_id: str | None = None,
    ) -> ReviewItem:
        item = ReviewItem(
            item_id=_nonempty(item_id, "item_id", 256),
            created_at=_now(),
            failure_class=failure_class,
            content=_nonempty(content, "content"),
            root_cause=_nonempty(root_cause, "root_cause", 256),
            detail=_nonempty(detail, "detail"),
            target_memory_id=target_memory_id,
            target_claim_id=target_claim_id,
        )
        item.validate()
        items = self._load()
        if any(i.get("item_id") == item.item_id for i in items):
            raise ReviewQueueError("duplicate review item id")
        items.append(item.to_dict())
        self._save(items)
        return item

    def list_items(self, *, include_resolved: bool = True) -> list[ReviewItem]:
        items = [ReviewItem.from_dict(i) for i in self._load()]
        if not include_resolved:
            items = [i for i in items if i.status == STATUS_PENDING]
        return items

    def resolve(
        self,
        item_id: str,
        *,
        resolution: str,
        operator_note: str = "",
        target_memory_id: str | None = None,
        target_claim_id: str | None = None,
    ) -> ReviewItem:
        if resolution not in VALID_RESOLUTIONS:
            raise ReviewQueueError("unsupported resolution")
        items = self._load()
        for index, raw in enumerate(items):
            if raw.get("item_id") != item_id:
                continue
            item = ReviewItem.from_dict(raw)
            if item.status == STATUS_RESOLVED:
                raise ReviewQueueError("review item is already resolved")
            resolved = ReviewItem(
                item_id=item.item_id,
                created_at=item.created_at,
                failure_class=item.failure_class,
                content=item.content,
                root_cause=item.root_cause,
                detail=item.detail,
                status=STATUS_RESOLVED,
                resolution=resolution,
                operator_note=operator_note[:2000],
                resolved_at=_now(),
                target_memory_id=target_memory_id or item.target_memory_id,
                target_claim_id=target_claim_id or item.target_claim_id,
            )
            resolved.validate()
            items[index] = resolved.to_dict()
            self._save(items)
            return resolved
        raise ReviewQueueError("review item not found")

    def counts(self) -> dict[str, int]:
        items = self.list_items()
        return {
            "total": len(items),
            "pending": sum(1 for i in items if i.status == STATUS_PENDING),
            "resolved": sum(1 for i in items if i.status == STATUS_RESOLVED),
        }
