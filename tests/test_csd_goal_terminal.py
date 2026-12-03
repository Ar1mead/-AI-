"""Tests for goal terminal transitions (Stage C)."""

from __future__ import annotations

import unittest

from core.csd.goal_terminal import (
    GoalState,
    GoalTransition,
    GoalTransitionError,
    apply_goal_transition,
    terminal_lineage,
)


def active(**kw):
    base = dict(goal_id="g1", version=1, status="active",
                statement="Learn to swim", scope="this year",
                criterion="can swim 100m", origin_refs=["m1"],
                revision_of=None, reason="created")
    base.update(kw)
    return GoalState(**base)


class GoalTerminalTests(unittest.TestCase):
    def test_satisfied(self):
        g = apply_goal_transition(active(), GoalTransition("satisfied", "criterion met"), next_version=2)
        self.assertEqual(g.status, "satisfied")
        self.assertEqual(g.version, 2)
        self.assertEqual(g.revision_of, 1)

    def test_abandoned(self):
        g = apply_goal_transition(active(), GoalTransition("abandoned", "no longer relevant"), next_version=2)
        self.assertEqual(g.status, "abandoned")

    def test_superseded_requires_successor(self):
        with self.assertRaises(GoalTransitionError):
            apply_goal_transition(active(), GoalTransition("superseded", "better goal"), next_version=2)
        g = apply_goal_transition(
            active(), GoalTransition("superseded", "replaced", successor_goal_id="g2"), next_version=2
        )
        self.assertEqual(g.successor_goal_id, "g2")

    def test_revision_requires_change(self):
        with self.assertRaises(GoalTransitionError):
            apply_goal_transition(active(), GoalTransition("revision", "no change"), next_version=2)

    def test_revision_keeps_history(self):
        g1 = active()
        g2 = apply_goal_transition(
            g1, GoalTransition("revision", "harder", statement="Swim 200m"), next_version=2
        )
        self.assertEqual(g2.statement, "Swim 200m")
        self.assertEqual(g1.statement, "Learn to swim")
        chain = terminal_lineage([g1, g2], goal_id="g1")
        self.assertEqual([g.version for g in chain], [1, 2])

    def test_terminal_is_final(self):
        done = apply_goal_transition(active(), GoalTransition("satisfied", "done"), next_version=2)
        with self.assertRaises(GoalTransitionError):
            apply_goal_transition(done, GoalTransition("revision", "x", statement="y"), next_version=3)

    def test_version_must_advance(self):
        with self.assertRaises(GoalTransitionError):
            apply_goal_transition(active(), GoalTransition("satisfied", "x"), next_version=1)

    def test_bad_input(self):
        with self.assertRaises(GoalTransitionError):
            GoalTransition("invented", "x")
        self.assertEqual(terminal_lineage([active()], goal_id="missing"), [])

    def test_paused_goal_can_be_satisfied(self):
        paused = active(status="paused")
        g = apply_goal_transition(paused, GoalTransition("satisfied", "done anyway"), next_version=2)
        self.assertEqual(g.status, "satisfied")


if __name__ == "__main__":
    unittest.main()
