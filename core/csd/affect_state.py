"""Affect & drive state snapshot from accepted motivation signals (Stage C).

Motivation signals already carry kind in {interest, need, curiosity,
commitment, affect}. This module turns those accepted signals into a
"current affect/drive state" view, as planned by get_affect_and_drives() in the
state-authority boundary doc.

Key semantics (docs/design/motivation-signal-formation-and-lifecycle.md):
- affect is time- and context-bounded; it changes naturally and must NOT be
  treated as a stable preference or drive autonomous identity claims;
- interests/commitments are stable tendencies reassessed through evidence;
- "decay" is not a universal timer -- each kind has its own lifetime.

This is a pure, read-only aggregation. It never writes CSD and never turns a
proposal into accepted state. It only reads already-accepted signal records.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


AFFECT_KINDS = frozenset({"affect"})
DRIVE_KINDS = frozenset({"need", "curiosity"})
STABLE_KINDS = frozenset({"interest", "commitment"})
ALL_KINDS = AFFECT_KINDS | DRIVE_KINDS | STABLE_KINDS


class AffectStateError(ValueError):
    """An affect snapshot input is invalid."""


@dataclass(frozen=True)
class AffectSnapshot:
    affect: tuple[dict[str, Any], ...]
    drives: tuple[dict[str, Any], ...]
    stable: tuple[dict[str, Any], ...]
    source_version: int

    def payload(self) -> dict[str, Any]:
        return {
            "affect": [dict(a) for a in self.affect],
            "drives": [dict(d) for d in self.drives],
            "stable_tendencies": [dict(s) for s in self.stable],
            "source_version": self.source_version,
            "affect_is_transient": True,
        }


def _summary(signal: Mapping[str, Any]) -> dict[str, Any]:
    """Project a signal to a bounded, safe summary for the snapshot."""
    def text(key: str, limit: int = 1000) -> str | None:
        value = signal.get(key)
        return value[:limit] if isinstance(value, str) else None

    return {
        "signal_id": str(signal.get("signal_id", "")),
        "kind": str(signal.get("kind", "")),
        "statement": text("statement"),
        "scope": text("scope"),
        "status": str(signal.get("status", "")),
        "signal_version": signal.get("signal_version"),
        "interest_stage": signal.get("interest_stage"),
        "confidence": signal.get("confidence"),
        "supporting_event_ids": list(signal.get("supporting_event_ids", []))
        if isinstance(signal.get("supporting_event_ids", []), (list, tuple)) else [],
        "counter_evidence_event_ids": list(signal.get("counter_evidence_event_ids", []))
        if isinstance(signal.get("counter_evidence_event_ids", []), (list, tuple)) else [],
    }


def build_affect_snapshot(
    signals: Sequence[Mapping[str, Any]],
    *,
    source_version: int,
) -> AffectSnapshot:
    """Group accepted motivation signals into affect/drives/stable views.

    Signals with unknown kinds are ignored (never silently reclassified).
    The snapshot always marks affect as transient so downstream consumers
    cannot mistake a passing mood for a durable preference.
    """
    if not isinstance(signals, Sequence) or isinstance(signals, (str, bytes)):
        raise AffectStateError("signals must be a sequence")
    if not isinstance(source_version, int) or isinstance(source_version, bool) or source_version < 0:
        raise AffectStateError("source_version must be a non-negative integer")

    affect: list[dict[str, Any]] = []
    drives: list[dict[str, Any]] = []
    stable: list[dict[str, Any]] = []
    for signal in signals:
        if not isinstance(signal, Mapping):
            raise AffectStateError("each signal must be an object")
        kind = signal.get("kind")
        if kind not in ALL_KINDS:
            continue
        item = _summary(signal)
        if kind in AFFECT_KINDS:
            affect.append(item)
        elif kind in DRIVE_KINDS:
            drives.append(item)
        else:
            stable.append(item)
    return AffectSnapshot(tuple(affect), tuple(drives), tuple(stable), source_version)
