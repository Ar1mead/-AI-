"""CSD-owned preference/self-model revision event family (Stage C).

This mixin turns the pure preference reducer (preference_state.py) and the
evidence-sufficiency gate (evidence_sufficiency.py) into an authoritative CSD
event family: proposals are pending-only, decisions are CSD-owned, and the
projection is reconstructed from immutable events on every read and Recovery.

It follows the CognitiveMotivationMixin contract exactly. cognitive.py wiring
(constants, allowlists, dispatch, Recovery) is a separate, later step.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Mapping

from .preference_state import (
    AI_INTEREST_DOMAINS,
    USER_PREFERENCE_DOMAINS,
    PreferenceState,
    PreferenceStateError,
    apply_revision,
    propose_initial,
)
from .evidence_sufficiency import (
    Observation,
    judge_sufficiency,
)


PREFERENCE_PROPOSAL_EVENT = "cognition.preference_revision_proposed.v1"
PREFERENCE_DECISION_EVENT = "cognition.preference_revision_decided.v1"
PREFERENCE_POLICY_ID = "csd.preference-revision"
PREFERENCE_POLICY_VERSION = "0.1"
PREFERENCE_DECISION_SOURCE = "csd.authority.v1"

_OWNERS = {"user_preference", "ai_interest"}
_ACTIONS = {"propose", "strengthen", "weaken", "narrow", "broaden", "retire"}
_OUTCOMES = {"accepted", "rejected", "deferred", "needs_more_evidence"}
_CANON = dict(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _p_nonempty(value: Any, name: str, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    if len(value) > maximum:
        raise ValueError(f"{name} exceeds {maximum} characters")
    return value


def _p_id_list(value: Any, name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    for item in value:
        _p_nonempty(item, name + " item")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} contains duplicates")
    return list(value)


def _canonical(value: Any) -> str:
    return json.dumps(value, **_CANON)


class CognitivePreferenceMixin:
    """Mixin providing the preference revision CSD event family."""

    def _raise_cognitive_integrity(self, message: str) -> None:
        raise RuntimeError(message)

    # ---- proposal validation -------------------------------------------------

    def _validate_preference_proposal(
        self, db: Any, event: Any, *, current_sequence: int, validate_state: bool = True
    ) -> None:
        payload = event.payload
        allowed = {
            "proposal_id", "owner", "domain", "action", "statement", "scope",
            "confidence_delta", "target_state_id", "new_state_id",
            "support_event_ids", "counter_event_ids", "direct_correction",
            "reason", "origin", "based_on",
        }
        if set(payload) != allowed:
            raise ValueError("preference proposal contains missing or unsupported fields")
        _p_nonempty(payload["proposal_id"], "proposal_id")

        owner = _p_nonempty(payload["owner"], "owner")
        domain = _p_nonempty(payload["domain"], "domain")
        if owner not in _OWNERS:
            raise ValueError("unsupported preference owner")
        allowed_domains = USER_PREFERENCE_DOMAINS if owner == "user_preference" else AI_INTEREST_DOMAINS
        if domain not in allowed_domains:
            raise ValueError("domain not allowed for preference owner")

        action = _p_nonempty(payload["action"], "action")
        if action not in _ACTIONS:
            raise ValueError("unsupported preference action")
        _p_nonempty(payload["statement"], "statement", 1000)
        _p_nonempty(payload["scope"], "scope", 2000)
        _p_nonempty(payload["reason"], "reason", 2000)

        delta = payload["confidence_delta"]
        if not isinstance(delta, (int, float)) or isinstance(delta, bool) or not -1.0 <= float(delta) <= 1.0:
            raise ValueError("confidence_delta must be in [-1, 1]")
        if not isinstance(payload["direct_correction"], bool):
            raise ValueError("direct_correction must be a boolean")

        origin = payload["origin"]
        if not isinstance(origin, Mapping) or set(origin) != {"component", "version"}:
            raise ValueError("preference proposal origin must contain component and version")
        _p_nonempty(origin["component"], "origin.component")
        _p_nonempty(origin["version"], "origin.version")
        if event.source != f"preference-proposal:{origin['component']}":
            raise ValueError("preference proposal source/origin mismatch")

        based_on = payload["based_on"]
        if not isinstance(based_on, Mapping) or set(based_on) != {"state_version"}:
            raise ValueError("preference proposal based_on must contain state_version")
        version = based_on["state_version"]
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            raise ValueError("based_on.state_version must be a non-negative integer")

        support_ids = _p_id_list(payload["support_event_ids"], "support_event_ids")
        counter_ids = _p_id_list(payload["counter_event_ids"], "counter_event_ids")
        if set(support_ids) & set(counter_ids):
            raise ValueError("support and counter evidence event IDs must be disjoint")

        if action == "propose":
            _p_nonempty(payload["new_state_id"], "new_state_id")
            if payload["target_state_id"] is not None:
                raise ValueError("propose cannot target an existing state")
        else:
            if payload["new_state_id"] is not None:
                raise ValueError("revisions cannot supply new_state_id")
            _p_nonempty(payload["target_state_id"], "target_state_id")

        # Evidence must be earlier interaction events, matching the subject.
        for evidence_id in support_ids + counter_ids:
            row = db.execute(
                "SELECT sequence,event_type FROM events WHERE event_id=?", (evidence_id,)
            ).fetchone()
            if row is None or row["event_type"] != "experience.interaction_choice_recorded.v1":
                raise ValueError(f"preference evidence must reference an earlier interaction event: {evidence_id}")
            if int(row["sequence"]) >= current_sequence:
                raise ValueError("preference evidence must precede its proposal event")

        if validate_state and action != "propose":
            target = db.execute(
                "SELECT state_version,state_json FROM preferences WHERE state_id=?",
                (payload["target_state_id"],),
            ).fetchone()
            if target is None:
                raise ValueError("preference revision references an unknown state")
            state = json.loads(target["state_json"])
            if state["status"] != "active":
                raise ValueError("only active preference states can be revised")
            if state["owner"] != owner or state["domain"] != domain:
                raise ValueError("preference revision cannot change owner or domain")

    # ---- decision preparation (authoritative recomputation) ------------------

    def _prepare_preference_decision(
        self, db: Any, proposal_id: str, *, current_state_version: int, decision_time: str
    ) -> dict[str, Any]:
        row = db.execute(
            "SELECT proposal_json,proposal_event_id,status,decision_event_id "
            "FROM preference_proposals WHERE proposal_id=?",
            (proposal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(proposal_id)
        if row["decision_event_id"] is not None:
            return {"outcome": "already_decided"}
        proposal = json.loads(row["proposal_json"])
        evidence_ids = proposal["support_event_ids"] + proposal["counter_event_ids"]

        if proposal["based_on"]["state_version"] != current_state_version:
            return {
                "outcome": "deferred", "reason": "stale proposal state_version",
                "state": None, "evidence_event_ids": evidence_ids,
            }

        current_state = None
        if proposal["action"] != "propose":
            target = db.execute(
                "SELECT state_version,state_json FROM preferences WHERE state_id=?",
                (proposal["target_state_id"],),
            ).fetchone()
            if target is None:
                return {
                    "outcome": "deferred", "reason": "target preference state is no longer available",
                    "state": None, "evidence_event_ids": evidence_ids,
                }
            current_state = json.loads(target["state_json"])

        # Apply the evidence-sufficiency gate: a single encounter can never
        # promote a stable preference; a direct correction forces review.
        observations = []
        for evidence_id in proposal["support_event_ids"]:
            observations.append(self._preference_observation(db, evidence_id, is_correction=False))
        for evidence_id in proposal["counter_event_ids"]:
            observations.append(self._preference_observation(db, evidence_id, is_correction=proposal["direct_correction"]))
        verdict = judge_sufficiency(observations)
        if verdict.decision == "correction_review":
            return {
                "outcome": "needs_more_evidence", "reason": "direct correction requires review",
                "state": None, "evidence_event_ids": evidence_ids,
            }
        if proposal["action"] == "propose" and verdict.decision != "propose_ok":
            return {
                "outcome": "needs_more_evidence",
                "reason": f"insufficient evidence for stable proposal: {verdict.decision}",
                "state": None, "evidence_event_ids": evidence_ids,
            }

        try:
            if proposal["action"] == "propose":
                next_state = propose_initial(
                    state_id=proposal["new_state_id"], owner=proposal["owner"],
                    domain=proposal["domain"], statement=proposal["statement"],
                    scope=proposal["scope"], confidence=0.4,
                    support_refs=proposal["support_event_ids"],
                    counter_refs=proposal["counter_event_ids"],
                    independent_source_count=verdict.independent_encounters,
                    reason=proposal["reason"], tentative=False,
                )
            else:
                from .preference_state import PreferenceRevision
                revision = PreferenceRevision(
                    action=proposal["action"], state_id=current_state["state_id"],
                    reason=proposal["reason"], statement=proposal["statement"],
                    scope=proposal["scope"], confidence_delta=proposal["confidence_delta"],
                    new_support_refs=tuple(proposal["support_event_ids"]),
                    new_counter_refs=tuple(proposal["counter_event_ids"]),
                    direct_correction=proposal["direct_correction"],
                )
                current = PreferenceState(
                    state_id=current_state["state_id"], owner=current_state["owner"],
                    domain=current_state["domain"], statement=current_state["statement"],
                    scope=current_state["scope"], confidence=current_state["confidence"],
                    status=current_state["status"], version=current_state["version"],
                    revision_of=current_state["revision_of"],
                    support_refs=tuple(current_state["support_refs"]),
                    counter_refs=tuple(current_state["counter_refs"]),
                    independent_source_count=current_state["independent_source_count"],
                    reason=current_state["reason"],
                )
                next_state = apply_revision(
                    current, revision, next_state_id=current.state_id
                )
        except (PreferenceStateError, ValueError) as exc:
            return {
                "outcome": "rejected", "reason": f"preference reducer rejected: {exc}",
                "state": None, "evidence_event_ids": evidence_ids,
            }

        return {
            "outcome": "accepted",
            "reason": "preference revision passed CSD evidence and lifecycle checks",
            "state": next_state.payload(),
            "evidence_event_ids": evidence_ids,
        }

    def _preference_observation(self, db: Any, event_id: str, *, is_correction: bool) -> Observation:
        row = db.execute(
            "SELECT payload_ref FROM events WHERE event_id=?", (event_id,)
        ).fetchone()
        if row is None:
            self._raise_cognitive_integrity("preference evidence event is missing")
        payload_row = db.execute(
            "SELECT payload_json FROM payloads WHERE payload_ref=?", (row["payload_ref"],)
        ).fetchone()
        payload = json.loads(payload_row["payload_json"])
        encounter_id = payload.get("encounter_id") or event_id
        return Observation(
            encounter_id=str(encounter_id), event_id=event_id,
            is_direct_statement=True, is_correction=is_correction,
            confidence=0.7,
        )

    # ---- decision application ------------------------------------------------

    def _apply_preference_decision(self, db: Any, event: Any) -> None:
        payload = event.payload
        proposal_id = _p_nonempty(payload.get("proposal_id"), "decision.proposal_id")
        proposal = db.execute(
            "SELECT proposal_event_id,decision_event_id FROM preference_proposals WHERE proposal_id=?",
            (proposal_id,),
        ).fetchone()
        if proposal is None:
            self._raise_cognitive_integrity("preference decision references missing proposal")
        if proposal["decision_event_id"] is not None:
            self._raise_cognitive_integrity("preference proposal has more than one decision")
        if payload.get("proposal_event_id") != proposal["proposal_event_id"]:
            self._raise_cognitive_integrity("preference decision proposal event mismatch")

        event_row = db.execute(
            "SELECT sequence FROM events WHERE event_id=?", (event.event_id,)
        ).fetchone()
        if event_row is None:
            self._raise_cognitive_integrity("preference decision event is missing from history")
        sequence = int(event_row["sequence"])
        decision_number = self._decision_replay_context_for(
            db
        ).decision_number_for(PREFERENCE_DECISION_EVENT, sequence)
        if (
            event.event_id != f"csd-preference-decision:{proposal_id}:{decision_number}"
            or event.correlation_id != f"preference-proposal:{proposal_id}"
        ):
            self._raise_cognitive_integrity("preference decision event identity or correlation_id mismatch")

        current_version = self._authoritative_state_version(db, through_sequence=sequence - 1)
        if payload.get("evaluated_state_version") != current_version:
            self._raise_cognitive_integrity("preference decision evaluated against stale state_version")

        prior = self._accepted_transition_count(
            db, {PREFERENCE_DECISION_EVENT}, through_sequence=sequence - 1
        )
        projected = int(db.execute("SELECT COUNT(*) FROM preference_versions").fetchone()[0])
        if prior != projected:
            self._raise_cognitive_integrity("preference version projection is out of sync")

        prepared = self._prepare_preference_decision(
            db, proposal_id, current_state_version=current_version, decision_time=event.occurred_at
        )
        expected = {
            "proposal_id": proposal_id,
            "proposal_event_id": proposal["proposal_event_id"],
            "outcome": prepared["outcome"],
            "policy": {"id": PREFERENCE_POLICY_ID, "version": PREFERENCE_POLICY_VERSION},
            "evidence_event_ids": prepared.get("evidence_event_ids", []),
            "state": prepared.get("state"),
            "transition_id": payload.get("transition_id"),
            "reason": prepared.get("reason", "already decided"),
            "evaluated_state_version": current_version,
        }
        if set(payload) != set(expected):
            self._raise_cognitive_integrity("preference decision contains missing or unsupported fields")
        for key, value in expected.items():
            if payload.get(key) != value:
                self._raise_cognitive_integrity(f"preference decision {key} does not match CSD evaluation")

        outcome = prepared["outcome"]
        if outcome not in _OUTCOMES:
            self._raise_cognitive_integrity("invalid preference decision outcome")
        transition_id = payload.get("transition_id")
        if outcome == "accepted":
            if transition_id != f"csd-preference-transition:{proposal_id}":
                self._raise_cognitive_integrity("preference transition_id does not match proposal identity")
            state = prepared["state"]
            state_json = _canonical(state)
            try:
                db.execute(
                    "INSERT INTO preference_versions(state_id,state_version,decision_event_id,transition_id,state_json) VALUES (?,?,?,?,?)",
                    (state["state_id"], state["version"], event.event_id, transition_id, state_json),
                )
                db.execute(
                    "INSERT INTO preferences(state_id,state_version,decision_event_id,transition_id,state_json) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(state_id) DO UPDATE SET state_version=excluded.state_version,decision_event_id=excluded.decision_event_id,transition_id=excluded.transition_id,state_json=excluded.state_json",
                    (state["state_id"], state["version"], event.event_id, transition_id, state_json),
                )
            except Exception as exc:
                self._raise_cognitive_integrity(f"preference projection update failed: {exc}")
        elif transition_id is not None or payload.get("state") is not None:
            self._raise_cognitive_integrity("non-accepted preference decision cannot contain a transition")

        db.execute(
            "UPDATE preference_proposals SET status=?,decision_event_id=? WHERE proposal_id=?",
            (outcome, event.event_id, proposal_id),
        )

    # ---- projection dispatch -------------------------------------------------

    def _apply_preference_projection_event(
        self, db: Any, event: Any, sequence: int, *, internal: bool
    ) -> None:
        if event.event_type == PREFERENCE_PROPOSAL_EVENT:
            if internal:
                raise ValueError("preference proposal events must use public Event Submit")
            payload_json = _canonical(dict(event.payload))
            digest = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            proposal_id = _p_nonempty(event.payload.get("proposal_id"), "proposal_id")
            existing = db.execute(
                "SELECT proposal_digest FROM preference_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            if existing is not None:
                if existing["proposal_digest"] != digest:
                    raise ValueError("preference proposal identity conflict")
                origin = event.payload.get("origin")
                if (
                    not isinstance(origin, Mapping)
                    or set(origin) != {"component", "version"}
                    or event.source != f"preference-proposal:{origin.get('component')}"
                ):
                    raise ValueError("duplicate preference proposal source/origin mismatch")
                return
            self._validate_preference_proposal(db, event, current_sequence=sequence)
            db.execute(
                "INSERT INTO preference_proposals(proposal_id,proposal_digest,proposal_event_id,proposal_json,status,decision_event_id) "
                "VALUES (?,?,?,?, 'pending',NULL)",
                (proposal_id, digest, event.event_id, payload_json),
            )
            return
        if event.event_type == PREFERENCE_DECISION_EVENT:
            if not internal or event.source != PREFERENCE_DECISION_SOURCE:
                self._raise_cognitive_integrity("non-authoritative preference decision event")
            self._apply_preference_decision(db, event)
            return
        self._raise_cognitive_integrity(f"unhandled preference event type at sequence {sequence}")

    # ---- authority evaluation ------------------------------------------------

    def evaluate_preference_proposal(self, proposal_id: str) -> dict[str, Any]:
        """CSD authority path: evaluate a pending preference proposal."""
        _p_nonempty(proposal_id, "proposal_id")
        from .cognitive import CognitiveEvent

        with self._tx() as db:
            row = db.execute(
                "SELECT proposal_event_id,decision_event_id FROM preference_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise KeyError(proposal_id)
            if row["decision_event_id"] is not None:
                return {"status": "already_decided", "decision_event_id": row["decision_event_id"]}

            current_version = self._authoritative_state_version(db)
            self._assert_accepted_projection_consistent()
            self._assert_preference_projection_consistent()
            now = datetime.now(timezone.utc).isoformat()
            prepared = self._prepare_preference_decision(
                db, proposal_id, current_state_version=current_version, decision_time=now
            )
            decision_no = self._decision_replay_context_for(db).decision_count_for(
                PREFERENCE_DECISION_EVENT
            ) + 1
            decision_event_id = f"csd-preference-decision:{proposal_id}:{decision_no}"
            outcome = prepared["outcome"]
            transition_id = f"csd-preference-transition:{proposal_id}" if outcome == "accepted" else None
            decision_payload = {
                "proposal_id": proposal_id,
                "proposal_event_id": row["proposal_event_id"],
                "outcome": outcome,
                "policy": {"id": PREFERENCE_POLICY_ID, "version": PREFERENCE_POLICY_VERSION},
                "evidence_event_ids": prepared.get("evidence_event_ids", []),
                "state": prepared.get("state"),
                "transition_id": transition_id,
                "reason": prepared.get("reason", "preference proposal already decided"),
                "evaluated_state_version": current_version,
            }
            event = CognitiveEvent(
                event_id=decision_event_id, occurred_at=now,
                correlation_id=f"preference-proposal:{proposal_id}",
                event_type=PREFERENCE_DECISION_EVENT,
                source=PREFERENCE_DECISION_SOURCE, payload=decision_payload,
            )
            payload_json = self._validate_event(event, internal=True)
            appended = self._append_event_in_transaction(db, event, payload_json, internal=True)
            return {
                "status": outcome, "decision_event_id": decision_event_id,
                "sequence": appended["sequence"], "reason": prepared.get("reason"),
            }

    # ---- read APIs -----------------------------------------------------------

    def get_preference_proposal(self, proposal_id: str) -> dict[str, Any]:
        _p_nonempty(proposal_id, "proposal_id")
        self._assert_preference_projection_consistent()
        row = self._db.execute(
            "SELECT proposal_json,proposal_digest,proposal_event_id,status,decision_event_id "
            "FROM preference_proposals WHERE proposal_id=?", (proposal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(proposal_id)
        payload = json.loads(row["proposal_json"])
        digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
        if digest != row["proposal_digest"]:
            self._raise_cognitive_integrity("preference proposal projection digest mismatch")
        return {
            "proposal": payload, "proposal_digest": "sha256:" + row["proposal_digest"],
            "proposal_event_id": row["proposal_event_id"], "status": row["status"],
            "decision_event_id": row["decision_event_id"],
        }

    def get_preferences(self) -> list[dict[str, Any]]:
        self._assert_preference_projection_consistent()
        rows = self._db.execute("SELECT state_json FROM preferences ORDER BY rowid").fetchall()
        return [json.loads(row["state_json"]) for row in rows]

    def get_preference(self, state_id: str) -> dict[str, Any]:
        self._assert_preference_projection_consistent()
        _p_nonempty(state_id, "state_id")
        row = self._db.execute(
            "SELECT state_json FROM preferences WHERE state_id=?", (state_id,)
        ).fetchone()
        if row is None:
            raise KeyError(state_id)
        return json.loads(row["state_json"])

    # ---- projection consistency ----------------------------------------------

    def _assert_preference_projection_consistent(self) -> None:
        if not self._db.in_transaction:
            with self._read_tx():
                self._assert_preference_projection_consistent()
            return

        event_rows = self._db.execute(
            "SELECT e.event_id,e.event_type,e.sequence FROM events e "
            "WHERE e.event_type IN (?,?) ORDER BY e.sequence",
            (PREFERENCE_PROPOSAL_EVENT, PREFERENCE_DECISION_EVENT),
        ).fetchall()
        expected_proposals: dict[str, dict[str, Any]] = {}
        expected_decisions: dict[str, tuple[str, dict[str, Any]]] = {}
        for row in event_rows:
            event_record = self.get_event(row["event_id"])
            payload = event_record["payload"]
            proposal_id = payload.get("proposal_id")
            if not isinstance(proposal_id, str) or not proposal_id:
                self._raise_cognitive_integrity("preference event has no proposal_id")
            if row["event_type"] == PREFERENCE_PROPOSAL_EVENT:
                digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
                canonical = _canonical(payload)
                prior = expected_proposals.get(proposal_id)
                if prior is None:
                    expected_proposals[proposal_id] = {
                        "proposal_digest": digest, "proposal_event_id": row["event_id"],
                        "proposal_json": canonical, "sequence": int(row["sequence"]),
                    }
                elif prior["proposal_digest"] != digest:
                    self._raise_cognitive_integrity("preference proposal identity conflict in event history")
            else:
                if proposal_id in expected_decisions:
                    self._raise_cognitive_integrity("preference proposal has multiple decision events")
                expected_decisions[proposal_id] = (row["event_id"], payload, int(row["sequence"]))

        projection_rows = self._db.execute(
            "SELECT proposal_id,proposal_digest,proposal_event_id,proposal_json,status,decision_event_id "
            "FROM preference_proposals"
        ).fetchall()
        if len(projection_rows) != len(expected_proposals):
            self._raise_cognitive_integrity("preference proposal projection row count differs from event history")
        for row in projection_rows:
            expected = expected_proposals.get(row["proposal_id"])
            if expected is None:
                self._raise_cognitive_integrity("preference proposal projection has no source event")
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
                self._raise_cognitive_integrity("preference proposal projection differs from event history")
        if set(expected_decisions) - set(expected_proposals):
            self._raise_cognitive_integrity("preference decision references a missing proposal event")

        # Reconcile preference versions/current against accepted decisions.
        expected_versions: dict[tuple[str, int], str] = {}
        expected_version_meta: dict[tuple[str, int], tuple[str, str]] = {}
        for proposal_id, (decision_id, payload, sequence) in expected_decisions.items():
            if payload.get("outcome") != "accepted":
                continue
            state = payload.get("state")
            if not isinstance(state, Mapping):
                self._raise_cognitive_integrity("accepted preference decision has no state")
            key = (str(state.get("state_id")), int(state.get("version", 0)))
            expected_versions[key] = _canonical(state)
            expected_version_meta[key] = (
                str(decision_id),
                str(payload.get("transition_id") or ""),
            )
        version_rows = self._db.execute(
            "SELECT state_id,state_version,decision_event_id,transition_id,state_json "
            "FROM preference_versions"
        ).fetchall()
        if len(version_rows) != len(expected_versions):
            self._raise_cognitive_integrity("preference version projection row count differs from event history")
        for row in version_rows:
            key = (row["state_id"], int(row["state_version"]))
            expected_meta = expected_version_meta.get(key)
            if (
                expected_versions.get(key) != row["state_json"]
                or expected_meta is None
                or row["decision_event_id"] != expected_meta[0]
                or row["transition_id"] != expected_meta[1]
            ):
                self._raise_cognitive_integrity("preference version projection differs from event history")

        # Reconcile the current preference table against the latest accepted
        # version for each state_id. A current-only tamper or a rollback to an
        # older version must fail here, not silently pass the version check.
        latest_versions: dict[str, tuple[int, str]] = {}
        for (state_id, version), state_json in expected_versions.items():
            prior = latest_versions.get(state_id)
            if prior is None or version > prior[0]:
                latest_versions[state_id] = (version, state_json)
        current_rows = self._db.execute(
            "SELECT state_id,state_version,decision_event_id,transition_id,state_json FROM preferences"
        ).fetchall()
        if len(current_rows) != len(latest_versions):
            self._raise_cognitive_integrity("latest preference projection row count differs from event history")
        for row in current_rows:
            latest = latest_versions.get(row["state_id"])
            expected_meta = expected_version_meta.get((row["state_id"], latest[0])) if latest else None
            if (
                latest is None
                or int(row["state_version"]) != latest[0]
                or row["state_json"] != latest[1]
                or expected_meta is None
                or row["decision_event_id"] != expected_meta[0]
                or row["transition_id"] != expected_meta[1]
            ):
                self._raise_cognitive_integrity(
                    "latest preference projection differs from event history"
                )

    def _accepted_preference_count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM preference_versions").fetchone()[0])
