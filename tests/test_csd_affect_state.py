"""Tests for the affect/drive snapshot (Stage C)."""

from __future__ import annotations

import unittest

from core.csd.affect_state import AffectStateError, build_affect_snapshot


def sig(sid, kind, **kw):
    base = dict(signal_id=sid, kind=kind, statement=f"{kind} statement",
                scope="scope", status="active", signal_version=1,
                supporting_event_ids=["e1", "e2"], counter_evidence_event_ids=[])
    base.update(kw)
    return base


class AffectSnapshotTests(unittest.TestCase):
    def test_groups_all_kinds(self):
        signals = [
            sig("a1", "affect"), sig("d1", "need"), sig("d2", "curiosity"),
            sig("s1", "interest"), sig("s2", "commitment"),
        ]
        snap = build_affect_snapshot(signals, source_version=3)
        self.assertEqual([a["signal_id"] for a in snap.affect], ["a1"])
        self.assertEqual([d["signal_id"] for d in snap.drives], ["d1", "d2"])
        self.assertEqual([s["signal_id"] for s in snap.stable], ["s1", "s2"])
        self.assertEqual(snap.source_version, 3)

    def test_affect_marked_transient(self):
        snap = build_affect_snapshot([sig("a1", "affect")], source_version=0)
        self.assertTrue(snap.payload()["affect_is_transient"])

    def test_unknown_kind_ignored(self):
        snap = build_affect_snapshot([sig("x", "invented"), sig("a1", "affect")], source_version=0)
        self.assertEqual(len(snap.affect), 1)
        self.assertEqual(len(snap.drives), 0)

    def test_empty_signals(self):
        snap = build_affect_snapshot([], source_version=0)
        self.assertEqual(snap.payload()["affect"], [])

    def test_bad_signals_rejected(self):
        with self.assertRaises(AffectStateError):
            build_affect_snapshot("not a list", source_version=0)
        with self.assertRaises(AffectStateError):
            build_affect_snapshot([123], source_version=0)
        with self.assertRaises(AffectStateError):
            build_affect_snapshot([], source_version=-1)

    def test_summary_is_bounded(self):
        long_text = "x" * 5000
        snap = build_affect_snapshot([sig("a1", "affect", statement=long_text)], source_version=0)
        self.assertLessEqual(len(snap.affect[0]["statement"]), 1000)


if __name__ == "__main__":
    unittest.main()
