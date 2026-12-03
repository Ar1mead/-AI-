"""Direct adversarial tests for cross-episode durable event validators.

These functions guard the CSD history-binding boundary for cross-episode
review/proposal events. They are exercised indirectly through submission,
but never tested directly with tampered inputs. This module closes that gap
without changing any production behaviour.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from core.csd import (
    CognitiveEvent,
    CognitiveMemoryStore,
    GroundedMemoryCandidate,
    GroundedMemoryProposalPipeline,
    GroundedSourceAssertion,
    append_cross_episode_proposal,
    build_accepted_claim_reference_context,
)
from core.csd.cognitive import OBSERVATION_EVENT
from core.csd.cross_episode_proposals import (
    build_cross_episode_proposal,
    validate_cross_episode_proposal_event,
)
from core.csd.cross_episode_review import (
    CrossEpisodeReviewError,
    CrossEpisodeReviewPipeline,
    validate_cross_episode_review_event,
)


class FakeReviewer:
    reviewer_id = "test.validator_reviewer"
    reviewer_version = "0.1"

    def review_cross_episode(self, review_input):
        from core.csd.cross_episode_review import CrossEpisodeReviewCandidate
        return CrossEpisodeReviewCandidate(
            outcome="supported",
            confidence=0.6,
            reasoning_summary="Source supports a limited interpretation.",
            supporting_reference_keys=["support-01"],
            counter_evidence_reference_keys=[],
            scope_assessment="fits",
        )


class CrossEpisodeValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "validators.sqlite3")
        quote = "The user chose a quiet corner table."
        self.store.submit_event(CognitiveEvent(
            event_id="evt-validator-source",
            occurred_at="2026-11-20T08:00:00+00:00",
            correlation_id="corr-validator-source",
            event_type=OBSERVATION_EVENT,
            source="test.validator",
            payload={
                "observation_id": "obs-validator-source",
                "observation_kind": "text_fixture",
                "content": quote,
                "source_ref": "fixture://validator-source",
                "observed_at": "2026-11-20T07:59:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))

        class Provider:
            provider_id = "test.validator_provider"
            provider_version = "1"

            def propose_grounded(inner_self, observation, *, state_version):
                return [GroundedMemoryCandidate(
                    proposal_id="validator-memory-proposal",
                    memory_kind="episodic_candidate",
                    source_assertions=[GroundedSourceAssertion(
                        claim_id="claim-validator-table",
                        text=quote,
                        quoted_text=quote,
                        start=0,
                        end=len(quote),
                    )],
                )]

        GroundedMemoryProposalPipeline(self.store, Provider()).propose_from_observation(
            "evt-validator-source"
        )
        self.store.evaluate_proposal("validator-memory-proposal")
        memory = self.store.get_memories()[0]
        self.version = self.store.get_state_snapshot()["state_version"]
        context = build_accepted_claim_reference_context(
            self.store,
            [{"memory_id": memory["memory_id"], "claim_id": "claim-validator-table"}],
            expected_state_version=self.version,
        )
        proposal = build_cross_episode_proposal(
            self.store,
            self._proposal_payload(),
            context,
            proposal_id="validator-cross-proposal",
            provider_id="test.validator_model",
            provider_version="1",
            expected_state_version=self.version,
        )
        append_cross_episode_proposal(
            self.store, proposal, occurred_at="2026-11-20T08:10:00+00:00"
        )
        pipeline = CrossEpisodeReviewPipeline(self.store, FakeReviewer())
        artifact = pipeline.review_proposal("validator-cross-proposal")
        self.recorded = pipeline.record_review(artifact)

    def _proposal_payload(self):
        return {
            "schema_version": 1,
            "based_on_state_version": self.version,
            "candidate_kind": "preference_candidate",
            "owner": "user",
            "domain": "dining_environment",
            "statement": "The user may prefer quieter dining environments.",
            "scope": "Restaurant choices when atmosphere is relevant.",
            "exclusions": ["This does not imply a preference for isolation."],
            "confidence": 0.55,
            "uncertainty": "moderate",
            "reasoning_summary": "One accepted episode provides limited evidence.",
            "alternatives": ["The choice may have been situational."],
            "limitations": ["Only one independent source event is available."],
            "support_reference_keys": ["historical-claim-0001"],
            "counter_evidence_reference_keys": [],
        }

    def _stored_review(self):
        row = self.store._db.execute(
            "SELECT e.sequence,e.occurred_at,e.correlation_id,e.event_type,e.source,"
            "p.payload_json FROM events e JOIN payloads p ON p.payload_ref=e.payload_ref "
            "WHERE e.event_id=?",
            (self.recorded["event_id"],),
        ).fetchone()
        import json
        return row, json.loads(row["payload_json"])

    def _event_from(self, row, payload):
        return CognitiveEvent(
            event_id=self.recorded["event_id"],
            occurred_at=row["occurred_at"],
            correlation_id=row["correlation_id"],
            event_type=row["event_type"],
            source=row["source"],
            payload=payload,
        )

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_valid_recorded_review_passes_direct_validation(self):
        row, payload = self._stored_review()
        event = self._event_from(row, payload)
        validate_cross_episode_review_event(
            self.store, event, sequence=row["sequence"]
        )

    def test_tampered_reviewer_id_is_rejected(self):
        row, payload = self._stored_review()
        payload["reviewer"] = {"id": "attacker", "version": "0.1"}
        event = self._event_from(row, payload)
        with self.assertRaises(CrossEpisodeReviewError):
            validate_cross_episode_review_event(
                self.store, event, sequence=row["sequence"]
            )

    def test_tampered_proposal_digest_is_rejected(self):
        row, payload = self._stored_review()
        payload["proposal_digest"] = "sha256:" + "0" * 64
        event = self._event_from(row, payload)
        with self.assertRaises(CrossEpisodeReviewError):
            validate_cross_episode_review_event(
                self.store, event, sequence=row["sequence"]
            )

    def test_tampered_reviewed_at_is_rejected(self):
        row, payload = self._stored_review()
        payload["reviewed_at"] = "2020-01-01T00:00:00+00:00"
        event = self._event_from(row, payload)
        with self.assertRaises(CrossEpisodeReviewError):
            validate_cross_episode_review_event(
                self.store, event, sequence=row["sequence"]
            )

    def test_missing_required_field_is_rejected(self):
        row, payload = self._stored_review()
        payload.pop("review_input_digest")
        event = self._event_from(row, payload)
        with self.assertRaises(CrossEpisodeReviewError):
            validate_cross_episode_review_event(
                self.store, event, sequence=row["sequence"]
            )


class CrossEpisodeProposalValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CognitiveMemoryStore(Path(self.temp.name) / "proposal_validator.sqlite3")
        quote = "The user sat near the window."
        self.store.submit_event(CognitiveEvent(
            event_id="evt-propval-source",
            occurred_at="2026-11-20T08:00:00+00:00",
            correlation_id="corr-propval-source",
            event_type=OBSERVATION_EVENT,
            source="test.propval",
            payload={
                "observation_id": "obs-propval-source",
                "observation_kind": "text_fixture",
                "content": quote,
                "source_ref": "fixture://propval-source",
                "observed_at": "2026-11-20T07:59:00+00:00",
                "coverage": {"modality": "text", "complete_for_fixture": True},
            },
        ))

        class Provider:
            provider_id = "test.propval_provider"
            provider_version = "1"

            def propose_grounded(inner_self, observation, *, state_version):
                return [GroundedMemoryCandidate(
                    proposal_id="propval-memory-proposal",
                    memory_kind="episodic_candidate",
                    source_assertions=[GroundedSourceAssertion(
                        claim_id="claim-propval-window",
                        text=quote,
                        quoted_text=quote,
                        start=0,
                        end=len(quote),
                    )],
                )]

        GroundedMemoryProposalPipeline(self.store, Provider()).propose_from_observation(
            "evt-propval-source"
        )
        self.store.evaluate_proposal("propval-memory-proposal")
        memory = self.store.get_memories()[0]
        version = self.store.get_state_snapshot()["state_version"]
        context = build_accepted_claim_reference_context(
            self.store,
            [{"memory_id": memory["memory_id"], "claim_id": "claim-propval-window"}],
            expected_state_version=version,
        )
        proposal = build_cross_episode_proposal(
            self.store,
            {
                "schema_version": 1,
                "based_on_state_version": version,
                "candidate_kind": "preference_candidate",
                "owner": "user",
                "domain": "dining_environment",
                "statement": "The user may prefer window seats.",
                "scope": "Restaurant seating choices.",
                "exclusions": [],
                "confidence": 0.5,
                "uncertainty": "moderate",
                "reasoning_summary": "One accepted episode.",
                "alternatives": [],
                "limitations": ["Single source."],
                "support_reference_keys": ["historical-claim-0001"],
                "counter_evidence_reference_keys": [],
            },
            context,
            proposal_id="propval-cross-proposal",
            provider_id="test.propval_model",
            provider_version="1",
            expected_state_version=version,
        )
        self.recorded = append_cross_episode_proposal(
            self.store, proposal, occurred_at="2026-11-20T08:10:00+00:00"
        )

    def _stored(self):
        row = self.store._db.execute(
            "SELECT e.sequence,e.occurred_at,e.correlation_id,e.event_type,e.source,"
            "p.payload_json FROM events e JOIN payloads p ON p.payload_ref=e.payload_ref "
            "WHERE e.event_id=?",
            (self.recorded["event_id"],),
        ).fetchone()
        import json
        return row, json.loads(row["payload_json"])

    def _event_from(self, row, payload):
        return CognitiveEvent(
            event_id=self.recorded["event_id"],
            occurred_at=row["occurred_at"],
            correlation_id=row["correlation_id"],
            event_type=row["event_type"],
            source=row["source"],
            payload=payload,
        )

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_valid_recorded_proposal_passes_direct_validation(self):
        row, payload = self._stored()
        validate_cross_episode_proposal_event(
            self.store, self._event_from(row, payload), sequence=row["sequence"]
        )

    def test_invented_authority_field_is_rejected(self):
        row, payload = self._stored()
        payload["candidate"]["accepted"] = True
        with self.assertRaises(ValueError):
            validate_cross_episode_proposal_event(
                self.store, self._event_from(row, payload), sequence=row["sequence"]
            )

    def test_tampered_support_reference_is_rejected(self):
        row, payload = self._stored()
        payload["candidate"]["supporting_references"][0]["memory_id"] = "invented-memory"
        with self.assertRaises(ValueError):
            validate_cross_episode_proposal_event(
                self.store, self._event_from(row, payload), sequence=row["sequence"]
            )

    def test_wrong_state_version_is_rejected(self):
        row, payload = self._stored()
        payload["based_on_state_version"] = 999
        with self.assertRaises(ValueError):
            validate_cross_episode_proposal_event(
                self.store, self._event_from(row, payload), sequence=row["sequence"]
            )


if __name__ == "__main__":
    unittest.main()
