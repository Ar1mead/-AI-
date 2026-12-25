"""CSD-owned goal terminal-outcome event family (Stage C step 3).

Records reasoned completion/abandonment/supersession/revision decisions for
existing goals. Per design contract §3.14, this is a SEPARATE family: it never
silently mutates the goals/goal_versions projections. Every outcome is backed
by cited evidence (resolution interaction events) and stored as an immutable
decision with a versioned projection.

Follows the CognitivePreferenceMixin contract. cognitive.py wiring is separate.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Mapping

from .goal_terminal import (
    GoalState, GoalTransition, GoalTransitionError,
    apply_goal_transition, TERMINAL,
    STATUS_ACTIVE, STATUS_CANDIDATE, STATUS_PAUSED,
)


GOAL_TERMINAL_PROPOSAL_EVENT = "cognition.goal_terminal_proposed.v1"
GOAL_TERMINAL_DECISION_EVENT = "cognition.goal_terminal_decided.v1"
GOAL_TERMINAL_POLICY_ID = "csd.goal-terminal-outcome"
GOAL_TERMINAL_POLICY_VERSION = "0.1"
GOAL_TERMINAL_DECISION_SOURCE = "csd.authority.v1"

_ACTIONS = frozenset({"satisfied", "abandoned", "superseded", "revision"})
_OUTCOMES = {"accepted", "rejected", "deferred", "needs_more_evidence"}
_CANON = dict(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
_RESOLUTION_EVENT = "experience.interaction_choice_recorded.v1"


def _g_nonempty(value: Any, name: str, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(value) > maximum:
        raise ValueError(f"{name} exceeds {maximum} characters")
    return value


def _g_id_list(value: Any, name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    for item in value:
        _g_nonempty(item, name + " item")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} contains duplicates")
    return list(value)


def _canonical(value: Any) -> str:
    return json.dumps(value, **_CANON)


class CognitiveGoalTerminalMixin:
    """Mixin providing the goal terminal-outcome CSD event family."""

    def _raise_cognitive_integrity(self, message: str) -> None:
        raise RuntimeError(message)

    # ---- proposal validation -------------------------------------------------

    def _validate_goal_terminal_proposal(
        self, db: Any, event: Any, *, current_sequence: int, validate_state: bool = True
    ) -> None:
        payload = event.payload
        allowed = {
            "proposal_id", "target_goal_id", "expected_goal_version", "action",
            "statement", "scope", "successor_goal_id", "evidence_event_ids",
            "reason", "origin", "based_on",
        }
        if set(payload) != allowed:
            raise ValueError("goal terminal proposal contains missing or unsupported fields")
        _g_nonempty(payload["proposal_id"], "proposal_id")
        _g_nonempty(payload["target_goal_id"], "target_goal_id")
        action = _g_nonempty(payload["action"], "action")
        if action not in _ACTIONS:
            raise ValueError("unsupported goal terminal action")
        _g_nonempty(payload["reason"], "reason", 2000)

        version = payload["expected_goal_version"]
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("expected_goal_version must be a positive integer")

        origin = payload["origin"]
        if not isinstance(origin, Mapping) or set(origin) != {"component", "version"}:
            raise ValueError("goal terminal proposal origin must contain component and version")
        _g_nonempty(origin["component"], "origin.component")
        _g_nonempty(origin["version"], "origin.version")
        if event.source != f"goal-terminal-proposal:{origin['component']}":
            raise ValueError("goal terminal proposal source/origin mismatch")

        based_on = payload["based_on"]
        if not isinstance(based_on, Mapping) or set(based_on) != {"state_version"}:
            raise ValueError("goal terminal proposal based_on must contain state_version")
        if not isinstance(based_on["state_version"], int) or isinstance(based_on["state_version"], bool) or based_on["state_version"] < 0:
            raise ValueError("based_on.state_version must be a non-negative integer")

        statement = payload["statement"]
        scope = payload["scope"]
        successor = payload["successor_goal_id"]
        if statement is not None:
            _g_nonempty(statement, "statement", 1000)
        if scope is not None:
            _g_nonempty(scope, "scope", 2000)
        if action == "revision" and statement is None and scope is None:
            raise ValueError("revision requires a new statement or scope")
        if action == "superseded":
            _g_nonempty(successor, "successor_goal_id")
        elif successor is not None:
            raise ValueError("successor_goal_id only valid for superseded")

        evidence_ids = _g_id_list(payload["evidence_event_ids"], "evidence_event_ids")
        if not evidence_ids:
            raise ValueError("goal terminal decision requires outcome evidence")
        for evidence_id in evidence_ids:
            row = db.execute(
                "SELECT sequence,event_type FROM events WHERE event_id=?", (evidence_id,)
            ).fetchone()
            if row is None or row["event_type"] != _RESOLUTION_EVENT:
                raise ValueError(f"goal terminal evidence must reference an interaction event: {evidence_id}")
            if int(row["sequence"]) >= current_sequence:
                raise ValueError("goal terminal evidence must precede its proposal event")

        if validate_state:
            target = db.execute(
                "SELECT goal_json FROM goals WHERE goal_id=?",
                (payload["target_goal_id"],),
            ).fetchone()
            if target is None:
                raise ValueError("goal terminal proposal references an unknown goal")
            goal = json.loads(target["goal_json"])
            if goal.get("status") not in {STATUS_ACTIVE, STATUS_CANDIDATE, STATUS_PAUSED}:
                raise ValueError("only active/candidate/paused goals can reach a terminal state")

    # ---- decision preparation ------------------------------------------------

    def _goal_terminal_state(self, db: Any, goal_id: str) -> GoalState:
        row = db.execute(
            "SELECT goal_json FROM goals WHERE goal_id=?", (goal_id,)
        ).fetchone()
        if row is None:
            self._raise_cognitive_integrity("goal for terminal decision is missing")
        goal = json.loads(row["goal_json"])
        return GoalState(
            goal_id=str(goal["goal_id"]), version=int(goal["goal_version"]),
            status=str(goal["status"]), statement=str(goal["desired_condition"]),
            scope=str(goal.get("rationale", "")),
            criterion=str(goal.get("success_condition", "")),
            origin_refs=tuple(str(s.get("signal_id", s)) if isinstance(s, Mapping) else str(s)
                              for s in goal.get("origin_signal_refs", [])),
            revision_of=None, reason=str(goal.get("rationale", "goal")),
        )

    def _prepare_goal_terminal_decision(
        self, db: Any, proposal_id: str, *, current_state_version: int, decision_time: str
    ) -> dict[str, Any]:
        row = db.execute(
            "SELECT proposal_json,proposal_event_id,status,decision_event_id "
            "FROM goal_terminal_proposals WHERE proposal_id=?",
            (proposal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(proposal_id)
        if row["decision_event_id"] is not None:
            return {"outcome": "already_decided"}
        proposal = json.loads(row["proposal_json"])
        evidence_ids = proposal["evidence_event_ids"]

        if proposal["based_on"]["state_version"] != current_state_version:
            return {
                "outcome": "deferred", "reason": "stale proposal state_version",
                "outcome_state": None, "evidence_event_ids": evidence_ids,
            }

        target = db.execute(
            "SELECT goal_json FROM goals WHERE goal_id=?",
            (proposal["target_goal_id"],),
        ).fetchone()
        if target is None:
            return {
                "outcome": "deferred", "reason": "target goal is no longer available",
                "outcome_state": None, "evidence_event_ids": evidence_ids,
            }
        goal = json.loads(target["goal_json"])
        if int(goal["goal_version"]) != proposal["expected_goal_version"]:
            return {
                "outcome": "deferred", "reason": "target goal version changed after proposal",
                "outcome_state": None, "evidence_event_ids": evidence_ids,
            }
        if goal.get("status") in TERMINAL:
            return {
                "outcome": "rejected", "reason": "goal is already in a terminal state",
                "outcome_state": None, "evidence_event_ids": evidence_ids,
            }

        # Evidence must be genuine resolution interaction events.
        for evidence_id in evidence_ids:
            evidence_row = db.execute(
                "SELECT payload_ref FROM events WHERE event_id=?", (evidence_id,)
            ).fetchone()
            payload_row = db.execute(
                "SELECT payload_json FROM payloads WHERE payload_ref=?",
                (evidence_row["payload_ref"],),
            ).fetchone()
            evidence_payload = json.loads(payload_row["payload_json"])
            if evidence_payload.get("evidence_kind") != "resolution":
                return {
                    "outcome": "rejected",
                    "reason": "goal terminal evidence must be resolution events",
                    "outcome_state": None, "evidence_event_ids": evidence_ids,
                }

        try:
            current = self._goal_terminal_state(db, proposal["target_goal_id"])
            transition = GoalTransition(
                action=proposal["action"], reason=proposal["reason"],
                statement=proposal["statement"], scope=proposal["scope"],
                successor_goal_id=proposal["successor_goal_id"],
            )
            next_state = apply_goal_transition(
                current, transition, next_version=current.version + 1
            )
        except (GoalTransitionError, ValueError) as exc:
            return {
                "outcome": "rejected", "reason": f"goal terminal reducer rejected: {exc}",
                "outcome_state": None, "evidence_event_ids": evidence_ids,
            }

        outcome_state = next_state.payload()
        outcome_state["evidence_event_ids"] = evidence_ids
        return {
            "outcome": "accepted",
            "reason": "goal terminal decision passed CSD evidence and lifecycle checks",
            "outcome_state": outcome_state,
            "evidence_event_ids": evidence_ids,
        }

    # ---- decision application ------------------------------------------------

    def _apply_goal_terminal_decision(self, db: Any, event: Any) -> None:
        payload = event.payload
        proposal_id = _g_nonempty(payload.get("proposal_id"), "decision.proposal_id")
        proposal = db.execute(
            "SELECT proposal_event_id,decision_event_id FROM goal_terminal_proposals WHERE proposal_id=?",
            (proposal_id,),
        ).fetchone()
        if proposal is None:
            self._raise_cognitive_integrity("goal terminal decision references missing proposal")
        if proposal["decision_event_id"] is not None:
            self._raise_cognitive_integrity("goal terminal proposal has more than one decision")
        if payload.get("proposal_event_id") != proposal["proposal_event_id"]:
            self._raise_cognitive_integrity("goal terminal decision proposal event mismatch")

        event_row = db.execute(
            "SELECT sequence FROM events WHERE event_id=?", (event.event_id,)
        ).fetchone()
        if event_row is None:
            self._raise_cognitive_integrity("goal terminal decision event is missing from history")
        sequence = int(event_row["sequence"])
        decision_number = self._decision_replay_context_for(db).decision_number_for(
            GOAL_TERMINAL_DECISION_EVENT, sequence
        )
        if (
            event.event_id != f"csd-goal-terminal-decision:{proposal_id}:{decision_number}"
            or event.correlation_id != f"goal-terminal-proposal:{proposal_id}"
        ):
            self._raise_cognitive_integrity("goal terminal decision identity/correlation mismatch")

        current_version = self._authoritative_state_version(db, through_sequence=sequence - 1)
        if payload.get("evaluated_state_version") != current_version:
            self._raise_cognitive_integrity("goal terminal decision evaluated against stale state_version")

        prior = self._accepted_transition_count(
            db, {GOAL_TERMINAL_DECISION_EVENT}, through_sequence=sequence - 1
        )
        projected = int(db.execute("SELECT COUNT(*) FROM goal_terminal_outcomes").fetchone()[0])
        if prior != projected:
            self._raise_cognitive_integrity("goal terminal outcome projection is out of sync")

        prepared = self._prepare_goal_terminal_decision(
            db, proposal_id, current_state_version=current_version, decision_time=event.occurred_at
        )
        expected = {
            "proposal_id": proposal_id,
            "proposal_event_id": proposal["proposal_event_id"],
            "outcome": prepared["outcome"],
            "policy": {"id": GOAL_TERMINAL_POLICY_ID, "version": GOAL_TERMINAL_POLICY_VERSION},
            "evidence_event_ids": prepared.get("evidence_event_ids", []),
            "outcome_state": prepared.get("outcome_state"),
            "transition_id": payload.get("transition_id"),
            "reason": prepared.get("reason", "already decided"),
            "evaluated_state_version": current_version,
        }
        if set(payload) != set(expected):
            self._raise_cognitive_integrity("goal terminal decision contains missing or unsupported fields")
        for key, value in expected.items():
            if payload.get(key) != value:
                self._raise_cognitive_integrity(f"goal terminal decision {key} does not match CSD evaluation")

        outcome = prepared["outcome"]
        if outcome not in _OUTCOMES:
            self._raise_cognitive_integrity("invalid goal terminal decision outcome")
        transition_id = payload.get("transition_id")
        if outcome == "accepted":
            if transition_id != f"csd-goal-terminal-transition:{proposal_id}":
                self._raise_cognitive_integrity("goal terminal transition_id does not match proposal identity")
            state = prepared["outcome_state"]
            state_json = _canonical(state)
            try:
                db.execute(
                    "INSERT INTO goal_terminal_outcomes(outcome_id,outcome_version,decision_event_id,transition_id,outcome_json) VALUES (?,?,?,?,?)",
                    (state["goal_id"], state["version"], event.event_id, transition_id, state_json),
                )
                db.execute(
                    "INSERT INTO goal_terminal_current(outcome_id,outcome_version,decision_event_id,transition_id,outcome_json) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(outcome_id) DO UPDATE SET outcome_version=excluded.outcome_version,decision_event_id=excluded.decision_event_id,transition_id=excluded.transition_id,outcome_json=excluded.outcome_json",
                    (state["goal_id"], state["version"], event.event_id, transition_id, state_json),
                )
            except Exception as exc:
                self._raise_cognitive_integrity(f"goal terminal projection update failed: {exc}")
        elif transition_id is not None or payload.get("outcome_state") is not None:
            self._raise_cognitive_integrity("non-accepted goal terminal decision cannot contain a transition")

        db.execute(
            "UPDATE goal_terminal_proposals SET status=?,decision_event_id=? WHERE proposal_id=?",
            (outcome, event.event_id, proposal_id),
        )

    # ---- projection dispatch -------------------------------------------------

    def _apply_goal_terminal_projection_event(
        self, db: Any, event: Any, sequence: int, *, internal: bool
    ) -> None:
        if event.event_type == GOAL_TERMINAL_PROPOSAL_EVENT:
            if internal:
                raise ValueError("goal terminal proposal events must use public Event Submit")
            payload_json = _canonical(dict(event.payload))
            digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            proposal_id = _g_nonempty(event.payload.get("proposal_id"), "proposal_id")
            existing = db.execute(
                "SELECT proposal_digest FROM goal_terminal_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            if existing is not None:
                if existing["proposal_digest"] != digest:
                    raise ValueError("goal terminal proposal identity conflict")
                origin = event.payload.get("origin")
                if (
                    not isinstance(origin, Mapping)
                    or set(origin) != {"component", "version"}
                    or event.source != f"goal-terminal-proposal:{origin.get('component')}"
                ):
                    raise ValueError("duplicate goal terminal proposal source/origin mismatch")
                return
            self._validate_goal_terminal_proposal(db, event, current_sequence=sequence)
            db.execute(
                "INSERT INTO goal_terminal_proposals(proposal_id,proposal_digest,proposal_event_id,proposal_json,status,decision_event_id) "
                "VALUES (?,?,?,?, 'pending',NULL)",
                (proposal_id, digest, event.event_id, payload_json),
            )
            return
        if event.event_type == GOAL_TERMINAL_DECISION_EVENT:
            if not internal or event.source != GOAL_TERMINAL_DECISION_SOURCE:
                self._raise_cognitive_integrity("non-authoritative goal terminal decision event")
            self._apply_goal_terminal_decision(db, event)
            return
        self._raise_cognitive_integrity(f"unhandled goal terminal event type at sequence {sequence}")

    # ---- authority evaluation ------------------------------------------------

    def evaluate_goal_terminal_proposal(self, proposal_id: str) -> dict[str, Any]:
        _g_nonempty(proposal_id, "proposal_id")
        from .cognitive import CognitiveEvent

        with self._tx() as db:
            row = db.execute(
                "SELECT proposal_event_id,decision_event_id FROM goal_terminal_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise KeyError(proposal_id)
            if row["decision_event_id"] is not None:
                return {"status": "already_decided", "decision_event_id": row["decision_event_id"]}

            current_version = self._authoritative_state_version(db)
            self._assert_accepted_projection_consistent()
            self._assert_goal_projection_consistent()
            self._assert_goal_terminal_projection_consistent()
            now = datetime.now(timezone.utc).isoformat()
            prepared = self._prepare_goal_terminal_decision(
                db, proposal_id, current_state_version=current_version, decision_time=now
            )
            decision_no = self._decision_replay_context_for(db).decision_count_for(
                GOAL_TERMINAL_DECISION_EVENT
            ) + 1
            decision_event_id = f"csd-goal-terminal-decision:{proposal_id}:{decision_no}"
            outcome = prepared["outcome"]
            transition_id = f"csd-goal-terminal-transition:{proposal_id}" if outcome == "accepted" else None
            decision_payload = {
                "proposal_id": proposal_id,
                "proposal_event_id": row["proposal_event_id"],
                "outcome": outcome,
                "policy": {"id": GOAL_TERMINAL_POLICY_ID, "version": GOAL_TERMINAL_POLICY_VERSION},
                "evidence_event_ids": prepared.get("evidence_event_ids", []),
                "outcome_state": prepared.get("outcome_state"),
                "transition_id": transition_id,
                "reason": prepared.get("reason", "goal terminal proposal already decided"),
                "evaluated_state_version": current_version,
            }
            event = CognitiveEvent(
                event_id=decision_event_id, occurred_at=now,
                correlation_id=f"goal-terminal-proposal:{proposal_id}",
                event_type=GOAL_TERMINAL_DECISION_EVENT,
                source=GOAL_TERMINAL_DECISION_SOURCE, payload=decision_payload,
            )
            payload_json = self._validate_event(event, internal=True)
            appended = self._append_event_in_transaction(db, event, payload_json, internal=True)
            return {
                "status": outcome, "decision_event_id": decision_event_id,
                "sequence": appended["sequence"], "reason": prepared.get("reason"),
            }

    # ---- read APIs -----------------------------------------------------------

    def get_goal_terminal_proposal(self, proposal_id: str) -> dict[str, Any]:
        _g_nonempty(proposal_id, "proposal_id")
        self._assert_goal_terminal_projection_consistent()
        row = self._db.execute(
            "SELECT proposal_json,proposal_digest,proposal_event_id,status,decision_event_id "
            "FROM goal_terminal_proposals WHERE proposal_id=?", (proposal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(proposal_id)
        payload = json.loads(row["proposal_json"])
        digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
        if digest != row["proposal_digest"]:
            self._raise_cognitive_integrity("goal terminal proposal projection digest mismatch")
        return {
            "proposal": payload, "proposal_digest": "sha256:" + row["proposal_digest"],
            "proposal_event_id": row["proposal_event_id"], "status": row["status"],
            "decision_event_id": row["decision_event_id"],
        }

    def get_goal_outcomes(self) -> list[dict[str, Any]]:
        self._assert_goal_terminal_projection_consistent()
        rows = self._db.execute("SELECT outcome_json FROM goal_terminal_current ORDER BY rowid").fetchall()
        return [json.loads(row["outcome_json"]) for row in rows]

    def get_goal_outcome(self, goal_id: str) -> dict[str, Any]:
        self._assert_goal_terminal_projection_consistent()
        _g_nonempty(goal_id, "goal_id")
        row = self._db.execute(
            "SELECT outcome_json FROM goal_terminal_current WHERE outcome_id=?", (goal_id,)
        ).fetchone()
        if row is None:
            raise KeyError(goal_id)
        return json.loads(row["outcome_json"])

    # ---- projection consistency ----------------------------------------------

    def _assert_goal_terminal_projection_consistent(self) -> None:
        if not self._db.in_transaction:
            with self._read_tx():
                self._assert_goal_terminal_projection_consistent()
            return

        event_rows = self._db.execute(
            "SELECT e.event_id,e.event_type,e.sequence FROM events e "
            "WHERE e.event_type IN (?,?) ORDER BY e.sequence",
            (GOAL_TERMINAL_PROPOSAL_EVENT, GOAL_TERMINAL_DECISION_EVENT),
        ).fetchall()
        expected_proposals: dict[str, dict[str, Any]] = {}
        expected_decisions: dict[str, tuple[str, dict[str, Any]]] = {}
        for row in event_rows:
            event_record = self.get_event(row["event_id"])
            payload = event_record["payload"]
            proposal_id = payload.get("proposal_id")
            if not isinstance(proposal_id, str) or not proposal_id:
                self._raise_cognitive_integrity("goal terminal event has no proposal_id")
            if row["event_type"] == GOAL_TERMINAL_PROPOSAL_EVENT:
                digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
                canonical = _canonical(payload)
                prior = expected_proposals.get(proposal_id)
                if prior is None:
                    expected_proposals[proposal_id] = {
                        "proposal_digest": digest, "proposal_event_id": row["event_id"],
                        "proposal_json": canonical,
                    }
                elif prior["proposal_digest"] != digest:
                    self._raise_cognitive_integrity("goal terminal proposal identity conflict in event history")
            else:
                if proposal_id in expected_decisions:
                    self._raise_cognitive_integrity("goal terminal proposal has multiple decision events")
                expected_decisions[proposal_id] = (row["event_id"], payload)

        projection_rows = self._db.execute(
            "SELECT proposal_id,proposal_digest,proposal_event_id,proposal_json,status,decision_event_id "
            "FROM goal_terminal_proposals"
        ).fetchall()
        if len(projection_rows) != len(expected_proposals):
            self._raise_cognitive_integrity("goal terminal proposal projection row count differs from event history")
        for row in projection_rows:
            expected = expected_proposals.get(row["proposal_id"])
            if expected is None:
                self._raise_cognitive_integrity("goal terminal proposal projection has no source event")
            decision = expected_decisions.get(row["proposal_id"])
            expected_status = decision[1].get("outcome") if decision else "pending"
            expected_decision_id = decision[0] if decision else None
            if (
                row["proposal_digest"] != expected["proposal_digest"]
                or row["proposal_event_id"] != expected["proposal_event_id"]
                or row["proposal_json"] != expected["proposal_json"]
                or row["status"] != expected_status
                or row["decision_event_id"] != expected_decision_id
            ):
                self._raise_cognitive_integrity("goal terminal proposal projection differs from event history")
        if set(expected_decisions) - set(expected_proposals):
            self._raise_cognitive_integrity("goal terminal decision references a missing proposal event")

        expected_versions: dict[tuple[str, int], str] = {}
        expected_version_meta: dict[tuple[str, int], tuple[str, str]] = {}
        for decision_id, payload in expected_decisions.values():
            if payload.get("outcome") != "accepted":
                continue
            state = payload.get("outcome_state")
            if not isinstance(state, Mapping):
                self._raise_cognitive_integrity("accepted goal terminal decision has no state")
            key = (str(state.get("goal_id")), int(state.get("version", 0)))
            expected_versions[key] = _canonical(state)
            expected_version_meta[key] = (
                str(decision_id),
                str(payload.get("transition_id") or ""),
            )
        version_rows = self._db.execute(
            "SELECT outcome_id,outcome_version,decision_event_id,transition_id,outcome_json "
            "FROM goal_terminal_outcomes"
        ).fetchall()
        if len(version_rows) != len(expected_versions):
            self._raise_cognitive_integrity("goal terminal outcome projection row count differs from event history")
        for row in version_rows:
            key = (row["outcome_id"], int(row["outcome_version"]))
            expected_meta = expected_version_meta.get(key)
            if (
                expected_versions.get(key) != row["outcome_json"]
                or expected_meta is None
                or row["decision_event_id"] != expected_meta[0]
                or row["transition_id"] != expected_meta[1]
            ):
                self._raise_cognitive_integrity("goal terminal outcome projection differs from event history")

        # Reconcile the current goal-terminal table against the latest accepted
        # version for each goal_id. A current-only tamper or a rollback to an
        # older version must fail here, not silently pass the version check.
        latest_versions: dict[str, tuple[int, str]] = {}
        for (goal_id, version), state_json in expected_versions.items():
            prior = latest_versions.get(goal_id)
            if prior is None or version > prior[0]:
                latest_versions[goal_id] = (version, state_json)
        current_rows = self._db.execute(
            "SELECT outcome_id,outcome_version,decision_event_id,transition_id,outcome_json "
            "FROM goal_terminal_current"
        ).fetchall()
        if len(current_rows) != len(latest_versions):
            self._raise_cognitive_integrity(
                "latest goal terminal projection row count differs from event history"
            )
        for row in current_rows:
            latest = latest_versions.get(row["outcome_id"])
            expected_meta = (
                expected_version_meta.get((row["outcome_id"], latest[0])) if latest else None
            )
            if (
                latest is None
                or int(row["outcome_version"]) != latest[0]
                or row["outcome_json"] != latest[1]
                or expected_meta is None
                or row["decision_event_id"] != expected_meta[0]
                or row["transition_id"] != expected_meta[1]
            ):
                self._raise_cognitive_integrity(
                    "latest goal terminal projection differs from event history"
                )
