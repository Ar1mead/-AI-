"""Tests for ASM governed action attempts (Stage F)."""

from __future__ import annotations

import unittest

from core.asm import (
    ActionGovernanceError,
    authorization_decision,
    authorize,
    build_audit_record,
    can_retry,
    dispatch,
    mark_uncertain,
    verify,
)


def authorized():
    decision = authorization_decision(
        action_type="notify_owner", granted_by="policy",
        quiet_hours_ok=True, frequency_ok=True, confirmation_ok=True,
    )
    assert decision.allowed
    return authorize(
        attempt_id="a1", business_action_id="b1",
        action_type="notify_owner", granted_by="policy", reason="user asked",
        quiet_hours_ok=True, frequency_ok=True, confirmation_ok=True,
        evidence_refs=("evt-1",),
    )


class ASMGovernanceTests(unittest.TestCase):
    def test_policy_gates(self):
        self.assertFalse(authorization_decision(
            action_type="send_money", granted_by="policy",
            quiet_hours_ok=True, frequency_ok=True, confirmation_ok=True,
        ).allowed)
        self.assertFalse(authorization_decision(
            action_type="notify_owner", granted_by="policy",
            quiet_hours_ok=False, frequency_ok=True, confirmation_ok=True,
        ).allowed)

    def test_authorize_dispatch_verify(self):
        a = authorized()
        self.assertEqual(a.state, "authorized")
        d = dispatch(a, dispatch_ref="disp-1")
        self.assertEqual(d.state, "dispatched")
        v = verify(d, outcome="verified", verification_ref="ver-1")
        self.assertEqual(v.state, "verified")
        self.assertIn("ver-1", v.evidence_refs)

    def test_uncertain_outcome_never_retries(self):
        # THE core Stage F safety rule.
        d = dispatch(authorized(), dispatch_ref="disp-1")
        allowed, reason = can_retry(d)
        self.assertFalse(allowed)
        self.assertIn("uncertain", reason)
        u = mark_uncertain(d, reason_ref="timeout-1")
        self.assertEqual(u.state, "verification_pending")
        allowed, _ = can_retry(u)
        self.assertFalse(allowed)

    def test_definite_failure_allows_retry(self):
        d = dispatch(authorized(), dispatch_ref="disp-1")
        f = verify(d, outcome="failed", verification_ref="ver-1")
        allowed, reason = can_retry(f)
        self.assertTrue(allowed)
        self.assertIn("definite failure", reason)

    def test_success_cancelled_expired_no_retry(self):
        d = dispatch(authorized(), dispatch_ref="disp-1")
        for outcome in ["verified", "cancelled", "expired"]:
            v = verify(d, outcome=outcome, verification_ref=f"ver-{outcome}")
            self.assertFalse(can_retry(v)[0])

    def test_audit_record(self):
        d = dispatch(authorized(), dispatch_ref="disp-1")
        record = build_audit_record(d)
        self.assertTrue(record["auditable"])
        self.assertTrue(record["uncertain"])
        self.assertEqual(record["business_action_id"], "b1")
        self.assertEqual(record["dispatch_ref"], "disp-1")

    def test_bad_transitions(self):
        a = authorized()
        with self.assertRaises(ActionGovernanceError):
            mark_uncertain(a, reason_ref="x")  # not dispatched
        with self.assertRaises(ActionGovernanceError):
            verify(a, outcome="verified", verification_ref="v")  # not dispatched
        with self.assertRaises(ActionGovernanceError):
            dispatch(a, dispatch_ref="")


if __name__ == "__main__":
    unittest.main()
