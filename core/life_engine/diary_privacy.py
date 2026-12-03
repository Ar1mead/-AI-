"""Diary privacy & retention rules (Stage D prerequisite).

Design contract (motivation-and-life-engine-contract.md): diary content is a
separate PRIVATE artifact, never automatically converted into general memory;
privacy and retention rules are prerequisites before connecting real data.

This module is the pure decision layer for those rules:
- entries are private by default and require explicit authorization to read;
- diary never enters general-memory retrieval, Life snapshots, or proposal
  evidence;
- retention is an explicit duration decided by a caller/reviewer (this module
  never picks a threshold); expiry is a decision, physical erasure is a later
  authorized step;
- explicit deletion of one/all entries is always permitted and auditable.

It does not store content, does not delete anything, does not mutate CSD.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence


class DiaryPrivacyError(ValueError):
    """Malformed diary privacy/retention input."""


# Diary entries are never routed to these consumers.
FORBIDDEN_CONSUMERS = frozenset({
    "general_memory_retrieval", "life_snapshot", "proposal_evidence",
    "preference_inference", "goal_origin", "external_action",
})
# Read access must name one of these explicit authorizations.
READ_AUTHORIZATIONS = frozenset({"owner_explicit", "authorized_viewer"})


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise DiaryPrivacyError(f"{field} must be a non-empty timestamp string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise DiaryPrivacyError(f"{field} is not an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise DiaryPrivacyError(f"{field} must be timezone-aware")
    return parsed


@dataclass(frozen=True)
class DiaryEntryMeta:
    """Metadata about a private diary entry (never includes content here)."""

    entry_id: str
    created_at: str
    intent_source: str
    retention_days: int | None  # None = keep until explicitly deleted

    def __post_init__(self) -> None:
        if not isinstance(self.entry_id, str) or not self.entry_id.strip():
            raise DiaryPrivacyError("entry_id must be non-empty")
        _parse_timestamp(self.created_at, "created_at")
        if not isinstance(self.intent_source, str) or not self.intent_source.strip():
            raise DiaryPrivacyError("intent_source must be non-empty")
        if self.retention_days is not None and (
            not isinstance(self.retention_days, int)
            or isinstance(self.retention_days, bool)
            or self.retention_days <= 0
        ):
            raise DiaryPrivacyError("retention_days must be a positive integer or None")

    def payload(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "created_at": self.created_at,
            "intent_source": self.intent_source,
            "retention_days": self.retention_days,
            "is_private": True,
            "auto_converts_to_memory": False,
        }


@dataclass(frozen=True)
class RetentionDecision:
    entry_id: str
    expired: bool
    reason: str
    eligible_for_erasure: bool

    def payload(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "expired": self.expired,
            "reason": self.reason,
            "eligible_for_erasure": self.eligible_for_erasure,
            "physical_erasure_performed": False,
        }


def can_read(entry: DiaryEntryMeta, *, authorization: str) -> bool:
    """Explicit authorization required; private by default."""
    if not isinstance(entry, DiaryEntryMeta):
        raise DiaryPrivacyError("entry must be a DiaryEntryMeta")
    return authorization in READ_AUTHORIZATIONS


def can_route_to_consumer(consumer: str) -> bool:
    """Diary content must never be routed to general memory or action paths."""
    if not isinstance(consumer, str) or not consumer.strip():
        raise DiaryPrivacyError("consumer must be non-empty")
    return consumer not in FORBIDDEN_CONSUMERS


def evaluate_retention(
    entry: DiaryEntryMeta,
    *,
    now: str,
) -> RetentionDecision:
    """Decide whether an entry has expired. Never deletes or erases anything."""
    if not isinstance(entry, DiaryEntryMeta):
        raise DiaryPrivacyError("entry must be a DiaryEntryMeta")
    now_dt = _parse_timestamp(now, "now")
    created = _parse_timestamp(entry.created_at, "created_at")
    if entry.retention_days is None:
        return RetentionDecision(
            entry.entry_id, False,
            "no retention limit; kept until explicitly deleted", False,
        )
    expiry = created + timedelta(days=entry.retention_days)
    expired = now_dt >= expiry
    return RetentionDecision(
        entry.entry_id, expired,
        "retention window elapsed" if expired else "within retention window",
        expired,  # eligible, but physical erasure is a separate authorized step
    )


def deletion_decision(
    entry_ids: Sequence[str],
    *,
    scope: str,
) -> dict[str, Any]:
    """Explicit delete-one / delete-all decision (auditable, no erasure here)."""
    if scope not in {"one", "all"}:
        raise DiaryPrivacyError("scope must be 'one' or 'all'")
    if not isinstance(entry_ids, Sequence) or isinstance(entry_ids, (str, bytes)):
        raise DiaryPrivacyError("entry_ids must be a sequence")
    ids = list(entry_ids)
    if not all(isinstance(i, str) and i.strip() for i in ids):
        raise DiaryPrivacyError("entry_ids must be non-empty strings")
    if scope == "one" and len(ids) != 1:
        raise DiaryPrivacyError("scope='one' requires exactly one entry_id")
    return {
        "scope": scope,
        "entry_ids": ids,
        "authorized": True,
        "physical_erasure_performed": False,
        "reason": "explicit deletion authorized; physical erasure is a later step",
    }
