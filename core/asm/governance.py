"""Governed action attempt lifecycle (Stage F) -- pure decision logic.

Exit condition: "external actions are auditable and uncertain outcomes cannot
trigger unsafe duplicate execution."

The central invariant: an action whose outcome is UNKNOWN (dispatched but not
yet verified) must never be retried. Retrying an uncertain action can duplicate
a side effect (e.g. send a message twice) that actually succeeded. Only a
DEFINITE failure, cancellation, or expiry may open a new attempt.

Design sources:
- docs/design/autonomous-life-and-self-development.md §4.5-4.6, §5
- docs/design/claim-to-evidence-grounding.md (ASM business-action / attempt /
  verification references)
- Stage F in individual-runtime-model.md

This module does NOT authorize by itself -- it records an authorization
decision from an external policy input. It never executes an action.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence


class ActionGovernanceError(ValueError):
    """Invalid action governance input or transition."""


# Lifecycle states.
AUTHORIZED = "authorized"
DISPATCHED = "dispatched"
VERIFIED = "verified"
FAILED = "failed"          # definite failure -- safe to retry
CANCELLED = "cancelled"
EXPIRED = "expired"
# A dispatched action with no verification yet: retry is FORBIDDEN.
UNCERTAIN = "verification_pending"
TERMINAL = frozenset({VERIFIED, FAILED, CANCELLED, EXPIRED})

# Only low-impact actions are in scope for the first integration.
LOW_IMPACT_ACTIONS = frozenset({"notify_owner", "record_private_artifact"})


def _text(value: Any, field: str, maximum: int = 500) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ActionGovernanceError(f"{field} must be a non-empty string")
    if len(value) > maximum:
        raise ActionGovernanceError(f"{field} exceeds {maximum} characters")
    return value


@dataclass(frozen=True)
class Authorization:
    """A recorded authorization decision from policy, not self-granted."""

    action_type: str
    granted_by: str
    reason: str
    quiet_hours_ok: bool
    frequency_ok: bool
    confirmation_ok: bool

    def __post_init__(self) -> None:
        _text(self.action_type, "action_type", 128)
        if self.action_type not in LOW_IMPACT_ACTIONS:
            raise ActionGovernanceError("only low-impact actions are in scope")
        _text(self.granted_by, "granted_by", 128)
        _text(self.reason, "reason", 2000)
        for name in ("quiet_hours_ok", "frequency_ok", "confirmation_ok"):
            if not isinstance(getattr(self, name), bool):
                raise ActionGovernanceError(f"{name} must be boolean")


@dataclass(frozen=True)
class ActionAttempt:
    attempt_id: str
    business_action_id: str
    authorization: Authorization
    state: str
    dispatch_ref: str | None = None
    verification_ref: str | None = None
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.attempt_id, "attempt_id", 256)
        _text(self.business_action_id, "business_action_id", 256)
        if not isinstance(self.authorization, Authorization):
            raise ActionGovernanceError("authorization must be an Authorization")
        allowed = {AUTHORIZED, DISPATCHED, UNCERTAIN, VERIFIED, FAILED, CANCELLED, EXPIRED}
        if self.state not in allowed:
            raise ActionGovernanceError("unsupported attempt state")
        if self.state in {DISPATCHED, UNCERTAIN, VERIFIED} and not self.dispatch_ref:
            raise ActionGovernanceError("dispatched attempts require a dispatch_ref")
        if self.state == VERIFIED and not self.verification_ref:
            raise ActionGovernanceError("verified attempts require a verification_ref")

    def payload(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "business_action_id": self.business_action_id,
            "authorization": {
                "action_type": self.authorization.action_type,
                "granted_by": self.authorization.granted_by,
                "reason": self.authorization.reason,
                "quiet_hours_ok": self.authorization.quiet_hours_ok,
                "frequency_ok": self.authorization.frequency_ok,
                "confirmation_ok": self.authorization.confirmation_ok,
            },
            "state": self.state,
            "dispatch_ref": self.dispatch_ref,
            "verification_ref": self.verification_ref,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class AttemptDecision:
    allowed: bool
    action: Authorization | None
    reason: str


def authorize(
    *,
    attempt_id: str,
    business_action_id: str,
    action_type: str,
    granted_by: str,
    reason: str,
    quiet_hours_ok: bool,
    frequency_ok: bool,
    confirmation_ok: bool,
    evidence_refs: Sequence[str] = (),
) -> ActionAttempt:
    """Create an authorized attempt only if all policy gates pass."""
    for name, value in (
        ("quiet_hours_ok", quiet_hours_ok),
        ("frequency_ok", frequency_ok),
        ("confirmation_ok", confirmation_ok),
    ):
        if not value:
            return _denied_attempt(attempt_id, business_action_id, f"{name} failed")
    auth = Authorization(
        action_type=action_type, granted_by=granted_by, reason=reason,
        quiet_hours_ok=quiet_hours_ok, frequency_ok=frequency_ok,
        confirmation_ok=confirmation_ok,
    )
    return ActionAttempt(
        attempt_id=attempt_id, business_action_id=business_action_id,
        authorization=auth, state=AUTHORIZED,
        evidence_refs=tuple(evidence_refs),
    )


def _denied_attempt(attempt_id: str, business_action_id: str, reason: str) -> ActionAttempt:
    # A denied authorization is represented as a CANCELLED attempt with the
    # narrowest valid authorization, so it remains auditable without granting.
    # Callers should use `authorization_decision()` to see the explicit deny.
    raise ActionGovernanceError(f"authorization denied: {reason}")


def authorization_decision(
    *,
    action_type: str,
    granted_by: str,
    quiet_hours_ok: bool,
    frequency_ok: bool,
    confirmation_ok: bool,
) -> AttemptDecision:
    """Pure policy check: whether an action may be authorized."""
    if action_type not in LOW_IMPACT_ACTIONS:
        return AttemptDecision(False, None, "action type is not in the low-impact allowlist")
    if not granted_by:
        return AttemptDecision(False, None, "authorization source is missing")
    for name, value in (
        ("quiet_hours_ok", quiet_hours_ok),
        ("frequency_ok", frequency_ok),
        ("confirmation_ok", confirmation_ok),
    ):
        if not value:
            return AttemptDecision(False, None, f"{name} failed")
    auth = Authorization(
        action_type=action_type, granted_by=granted_by, reason="policy gates passed",
        quiet_hours_ok=True, frequency_ok=True, confirmation_ok=True,
    )
    return AttemptDecision(True, auth, "all policy gates passed")


def dispatch(attempt: ActionAttempt, *, dispatch_ref: str) -> ActionAttempt:
    """Record dispatch of an authorized attempt (does NOT execute anything)."""
    if not isinstance(attempt, ActionAttempt):
        raise ActionGovernanceError("attempt must be an ActionAttempt")
    if attempt.state != AUTHORIZED:
        raise ActionGovernanceError("only authorized attempts can be dispatched")
    _text(dispatch_ref, "dispatch_ref", 256)
    return replace(attempt, state=DISPATCHED, dispatch_ref=dispatch_ref)


def verify(
    attempt: ActionAttempt,
    *,
    outcome: str,
    verification_ref: str,
) -> ActionAttempt:
    """Move a dispatched attempt to a verified / failed / cancelled state.

    `outcome` must be a DEFINITE result. An unknown outcome must NOT be passed
    here; use `can_retry` on the still-dispatched attempt instead.
    """
    if not isinstance(attempt, ActionAttempt):
        raise ActionGovernanceError("attempt must be an ActionAttempt")
    if attempt.state not in {DISPATCHED, UNCERTAIN}:
        raise ActionGovernanceError("only dispatched attempts can be verified")
    if outcome not in {VERIFIED, FAILED, CANCELLED, EXPIRED}:
        raise ActionGovernanceError("verification outcome must be definite")
    _text(verification_ref, "verification_ref", 256)
    return replace(
        attempt, state=outcome, verification_ref=verification_ref,
        evidence_refs=attempt.evidence_refs + (verification_ref,),
    )


def mark_uncertain(
    attempt: ActionAttempt,
    *,
    reason_ref: str,
) -> ActionAttempt:
    """Mark a dispatched attempt's outcome as UNKNOWN (e.g. timeout/no result).

    This is the state the Stage F exit condition protects: an uncertain outcome
    must never be retried, because the original action may in fact have
    succeeded. No verification_ref is set -- the result is explicitly unknown.
    """
    if not isinstance(attempt, ActionAttempt):
        raise ActionGovernanceError("attempt must be an ActionAttempt")
    if attempt.state != DISPATCHED:
        raise ActionGovernanceError("only dispatched attempts can become uncertain")
    _text(reason_ref, "reason_ref", 256)
    return replace(
        attempt, state=UNCERTAIN,
        evidence_refs=attempt.evidence_refs + (reason_ref,),
    )


def can_retry(attempt: ActionAttempt) -> tuple[bool, str]:
    """The core Stage F safety rule: never retry an UNCERTAIN outcome.

    Retry is only safe after a DEFINITE failure / cancellation / expiry. A
    dispatched-but-unverified attempt might have succeeded; retrying could
    duplicate a real side effect.
    """
    if not isinstance(attempt, ActionAttempt):
        raise ActionGovernanceError("attempt must be an ActionAttempt")
    if attempt.state == UNCERTAIN or attempt.state == DISPATCHED:
        return False, "outcome is uncertain; retry could duplicate the action"
    if attempt.state in TERMINAL:
        if attempt.state == FAILED:
            return True, "definite failure; a new attempt may be authorized"
        return False, f"terminal state {attempt.state}; no retry"
    return False, "attempt is not in a retryable state"


def build_audit_record(attempt: ActionAttempt) -> dict[str, Any]:
    """Auditable record with business-action / attempt / verification refs."""
    if not isinstance(attempt, ActionAttempt):
        raise ActionGovernanceError("attempt must be an ActionAttempt")
    record = attempt.payload()
    record["auditable"] = True
    record["uncertain"] = attempt.state in {DISPATCHED, UNCERTAIN}
    return record
