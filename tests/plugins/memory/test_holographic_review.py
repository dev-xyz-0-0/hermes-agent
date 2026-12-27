"""Focused tests for the P1.4D-F read-only LLM memory review proposal engine
(plugins/memory/holographic/review.py) and its approval-gated application
(HolographicMemoryProvider.apply_review_proposals).

Covers:
- ReviewProposal schema (fail-closed validation)
- Deterministic proposal validation (namespace, active status, stale revision,
  candidate allowlisting, entity authorization)
- review_memory() read-only orchestration (no writes, graceful LLM failure)
- apply_review_proposals() operator application (bounded trust delta,
  confirm=True gate, non-trust ops pending, not model-callable)

All databases are isolated temp SQLite; nothing is persisted by review_memory
itself. apply_review_proposals writes only under explicit confirm=True.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic.review import (
    MAX_TRUST_DELTA,
    ReviewProposal,
    ReviewResult,
    generate_review_proposals,
    review_memory,
    validate_review_proposal,
    validate_review_proposals,
)
from plugins.memory.holographic.store import MemoryStore

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(db_path=tmp_path / "review.db", hrr_dim=32)
    yield s
    s.close()


def _make_provider(tmp_path, *, namespace="chat_a", review_enabled=True):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "review_provider.db"),
            "hrr_dim": 32,
            "memory_review_enabled": "true" if review_enabled else "false",
            "auto_capture": "false",
            "consolidation_enabled": "false",
        }
    )
    # Multi-tenant platform -> resolved namespace is "telegram:<chat_id>".
    provider.initialize(
        session_id=f"sess-{namespace}",
        platform="telegram",
        chat_id=namespace,
        hermes_home=str(tmp_path),
    )
    return provider


def _add_fact(store, content, namespace, category="general", trust_score=0.5):
    fid = store.add_fact(content, category=category, namespace=namespace)
    store._conn.execute("UPDATE facts SET trust_score = ? WHERE fact_id = ?", (trust_score, fid))
    store._conn.commit()
    return int(fid)


def _set_trust(store, fact_id, trust_score):
    store._conn.execute("UPDATE facts SET trust_score = ? WHERE fact_id = ?", (trust_score, fact_id))
    store._conn.commit()


def _add_entity(store, name, entity_type):
    cur = store._conn.execute(
        "INSERT INTO entities (name, entity_type) VALUES (?, ?)", (name, entity_type)
    )
    store._conn.commit()
    return int(cur.lastrowid)


def _link_fact_entity(store, fact_id, entity_id):
    store._conn.execute(
        "INSERT INTO fact_entities (fact_id, entity_id) VALUES (?, ?)", (fact_id, entity_id)
    )
    store._conn.commit()


def _revision(store, fact_id, namespace):
    row = store.read(
        "SELECT updated_at FROM facts WHERE fact_id = ? AND namespace = ?", (fact_id, namespace)
    )
    return row[0]["updated_at"]


def _raw_proposal(namespace="chat_a", **overrides):
    base = {
        "operation": "trust_proposal",
        "fact_id": 1,
        "revision": "2024-01-01T00:00:00",
        "supporting_fact_ids": [],
        "evidence_text": "supporting evidence",
        "rationale": "The fact is well supported.",
        "confidence": 0.8,
        "namespace": namespace,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# ReviewProposal schema
# ---------------------------------------------------------------------------


class TestReviewProposalSchema:
    def test_valid_trust_proposal(self, store):
        f1 = _add_fact(store, "alpha fact", "chat_a", trust_score=0.5)
        f2 = _add_fact(store, "beta fact", "chat_a", trust_score=0.5)
        rev = _revision(store, f1, "chat_a")
        p = ReviewProposal(
            operation="trust_proposal",
            fact_id=f1,
            revision=rev,
            supporting_fact_ids=(f2,),  # distinct supporting fact (not self)
            evidence_text="e",
            rationale="supported",
            confidence=0.8,
            namespace="chat_a",
        )
        assert p.operation == "trust_proposal"
        assert p.fact_id == f1
        assert p.confidence == 0.8

    def test_valid_relationship_proposal(self, store):
        f1 = _add_fact(store, "alpha fact", "chat_a")
        f2 = _add_fact(store, "beta fact", "chat_a")
        rev = _revision(store, f1, "chat_a")
        p = ReviewProposal(
            operation="relationship_proposal",
            fact_id=f1,
            revision=rev,
            target_fact_id=f2,
            relationship_type="uses",
            confidence=0.7,
            evidence_text="alpha uses beta",
            rationale="alpha depends on beta",
            namespace="chat_a",
        )
        assert p.relationship_type == "uses"

    def test_empty_operation_rejected(self):
        with pytest.raises(ValueError, match="operation must not be empty"):
            ReviewProposal(operation="", fact_id=1, revision="r", namespace="n")

    def test_disallowed_operation_rejected(self):
        with pytest.raises(ValueError, match="is not allowed"):
            ReviewProposal(operation="delete_everything", fact_id=1, revision="r", namespace="n")

    def test_non_positive_fact_id_rejected(self):
        with pytest.raises(ValueError, match="fact_id must be a positive integer"):
            ReviewProposal(operation="trust_proposal", fact_id=0, revision="r", namespace="n")

    def test_empty_revision_rejected(self):
        with pytest.raises(ValueError, match="revision must not be empty"):
            ReviewProposal(operation="trust_proposal", fact_id=1, revision="", namespace="n")

    def test_confidence_out_of_range_rejected(self):
        with pytest.raises(ValueError, match="confidence must be in \\[0, 1\\]"):
            ReviewProposal(
                operation="trust_proposal",
                fact_id=1,
                revision="r",
                confidence=1.5,
                namespace="n",
                supporting_fact_ids=(2,),
                rationale="x",
            )

    def test_empty_namespace_rejected(self):
        with pytest.raises(ValueError, match="namespace must not be empty"):
            ReviewProposal(operation="trust_proposal", fact_id=1, revision="r", namespace="")

    def test_self_reference_rejected(self):
        with pytest.raises(ValueError, match="target_fact_id must differ from fact_id"):
            ReviewProposal(
                operation="duplicate_proposal",
                fact_id=1,
                revision="r",
                target_fact_id=1,
                namespace="n",
            )

    def test_supporting_includes_self_rejected(self):
        # fact_id == 1 and supporting_fact_ids contains 1 -> self-reference -> rejected
        with pytest.raises(ValueError, match="supporting_fact_ids must not include the source fact_id"):
            ReviewProposal(
                operation="trust_proposal",
                fact_id=1,
                revision="r",
                supporting_fact_ids=(1,),
                rationale="x",
                namespace="n",
            )

    def test_relationship_requires_type(self):
        with pytest.raises(ValueError, match="relationship_proposal requires a relationship_type"):
            ReviewProposal(
                operation="relationship_proposal",
                fact_id=1,
                revision="r",
                target_fact_id=2,
                namespace="n",
            )

    def test_duplicate_requires_target(self):
        with pytest.raises(ValueError, match="requires a target_fact_id"):
            ReviewProposal(
                operation="duplicate_proposal",
                fact_id=1,
                revision="r",
                namespace="n",
            )

    def test_too_many_supporting_rejected(self):
        with pytest.raises(ValueError, match="exceeds"):
            ReviewProposal(
                operation="trust_proposal",
                fact_id=1,
                revision="r",
                supporting_fact_ids=tuple(range(1, 7)),  # 6 > MAX_SUPPORTING_FACTS (5)
                rationale="x",
                namespace="n",
            )


# ---------------------------------------------------------------------------
# Deterministic validation (fails closed)
# ---------------------------------------------------------------------------


class TestValidateReviewProposal:
    def test_valid_trust_proposal_passes(self, store):
        f1 = _add_fact(store, "alpha fact", "chat_a", trust_score=0.5)
        f2 = _add_fact(store, "beta fact", "chat_a", trust_score=0.5)
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            supporting_fact_ids=[f2],
            confidence=0.8,
        )
        p = validate_review_proposal(store, raw, namespace="chat_a")
        assert p is not None
        assert p.fact_id == f1
        assert p.confidence == 0.8
        assert p.namespace == "chat_a"

    def test_unknown_operation_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(namespace="chat_a", fact_id=f1, revision=rev, operation="bogus")
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_non_active_fact_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        store._conn.execute("UPDATE facts SET status = 'tombstone' WHERE fact_id = ?", (f1,))
        store._conn.commit()
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(namespace="chat_a", fact_id=f1, revision=rev)
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_wrong_namespace_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        # proposal's own namespace must match the authorized namespace
        raw = _raw_proposal(namespace="chat_a", fact_id=f1, revision=rev)
        assert validate_review_proposal(store, raw, namespace="chat_b") is None

    def test_stale_revision_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        # Make the DB revision differ from the proposal revision (CURRENT_TIMESTAMP
        # has 1-second resolution, so set it directly to be deterministic).
        store._conn.execute(
            "UPDATE facts SET updated_at = '2020-01-01T00:00:00' WHERE fact_id = ?", (f1,)
        )
        store._conn.commit()
        old_rev = "2019-01-01T00:00:00"  # proposal's stale revision
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=old_rev,
            supporting_fact_ids=[f2],
            confidence=0.8,
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_cross_namespace_target_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_b")
        rev1 = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev1,
            operation="duplicate_proposal",
            target_fact_id=f2,
            supporting_fact_ids=[],
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_entity_not_authorized_in_namespace_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        ent = _add_entity(store, "Acme", "org")
        # link entity only to a chat_b fact -> not authorized in chat_a
        f_b = _add_fact(store, "beta", "chat_b")
        _link_fact_entity(store, f_b, ent)
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="relationship_proposal",
            target_entity_id=ent,
            relationship_type="uses",
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_entity_authorized_when_linked_in_namespace(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        ent = _add_entity(store, "Acme", "org")
        _link_fact_entity(store, f1, ent)
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="relationship_proposal",
            target_entity_id=ent,
            relationship_type="uses",
        )
        p = validate_review_proposal(store, raw, namespace="chat_a")
        assert p is not None
        assert p.target_entity_id == ent

    def test_candidate_allowlisting_rejects_unknown_id(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            supporting_fact_ids=[99999],  # never presented to the LLM
            confidence=0.8,
        )
        allowed = frozenset({f1})
        assert validate_review_proposal(store, raw, namespace="chat_a", allowed_fact_ids=allowed) is None

    def test_trust_proposal_without_support_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(namespace="chat_a", fact_id=f1, revision=rev, supporting_fact_ids=[])
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_trust_proposal_without_rationale_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            supporting_fact_ids=[f2],
            rationale="",
            confidence=0.8,
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_relationship_without_type_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="relationship_proposal",
            target_fact_id=f2,
            relationship_type=None,
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_unsupported_relationship_type_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="relationship_proposal",
            target_fact_id=f2,
            relationship_type="married_to",
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_duplicate_without_target_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="duplicate_proposal",
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_importance_without_rationale_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="importance_proposal",
            rationale="",
            confidence=0.8,
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_bad_confidence_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            supporting_fact_ids=[f2],
            confidence="not-a-number",
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_self_target_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        rev = _revision(store, f1, "chat_a")
        raw = _raw_proposal(
            namespace="chat_a",
            fact_id=f1,
            revision=rev,
            operation="duplicate_proposal",
            target_fact_id=f1,
        )
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_missing_fact_rejected(self, store):
        rev = "2024-01-01T00:00:00"
        raw = _raw_proposal(namespace="chat_a", fact_id=99999, revision=rev)
        assert validate_review_proposal(store, raw, namespace="chat_a") is None

    def test_string_ids_coerced_in_parse(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        from plugins.memory.holographic.review import _parse_review_proposals

        parsed = _parse_review_proposals(
            json.dumps(
                [
                    {
                        "operation": "trust_proposal",
                        "fact_id": str(f1),
                        "revision": rev,
                        "supporting_fact_ids": [str(f2)],
                        "confidence": 0.8,
                        "evidence_text": "e",
                        "rationale": "supported",
                        "namespace": "chat_a",
                    }
                ]
            ),
            "chat_a",
        )
        assert len(parsed) == 1
        assert parsed[0]["fact_id"] == f1
        assert parsed[0]["supporting_fact_ids"] == [f2]


# ---------------------------------------------------------------------------
# review_memory() read-only orchestration
# ---------------------------------------------------------------------------


class TestReviewMemory:
    def test_returns_review_result_no_writes(self, store):
        _add_fact(store, "alpha fact", "chat_a")
        _add_fact(store, "beta fact", "chat_a")
        before = store._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]

        result = review_memory(store, query="alpha", namespace="chat_a", use_llm=False)

        assert isinstance(result, ReviewResult)
        assert result.dry_run is True
        assert result.namespace == "chat_a"
        assert result.llm_calls == 0
        assert result.proposals == []  # no LLM -> no proposals
        assert result.validated == []
        after = store._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        assert after == before  # read-only

    def test_llm_failure_degrades_gracefully(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        _add_fact(store, "alpha fact", "chat_a")

        def boom(*a, **k):
            raise RuntimeError("model down")

        monkeypatch.setattr(aux, "call_llm", boom)

        result = review_memory(store, query="alpha", namespace="chat_a", use_llm=True)
        assert result.proposals == []
        assert result.validated == []
        assert result.llm_calls == 0

    def test_llm_proposals_validated_and_returned(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        f1 = _add_fact(store, "alpha fact", "chat_a", trust_score=0.5)
        f2 = _add_fact(store, "alpha fact two", "chat_a", trust_score=0.5)  # matches query "alpha"
        rev1 = _revision(store, f1, "chat_a")

        def fake_call_llm(*a, **k):
            payload = json.dumps(
                [
                    {
                        "operation": "trust_proposal",
                        "fact_id": f1,
                        "revision": rev1,
                        "supporting_fact_ids": [f2],
                        "evidence_text": "beta confirms alpha",
                        "rationale": "beta corroborates alpha",
                        "confidence": 0.9,
                        "namespace": "chat_a",
                    },
                    {
                        "operation": "duplicate_proposal",
                        "fact_id": f1,
                        "revision": rev1,
                        "target_fact_id": f2,
                        "supporting_fact_ids": [],
                        "evidence_text": "paraphrase",
                        "rationale": "alpha and beta say the same thing",
                        "confidence": 0.6,
                        "namespace": "chat_a",
                    },
                    # stale revision -> must be rejected by validation
                    {
                        "operation": "trust_proposal",
                        "fact_id": f1,
                        "revision": "1999-01-01T00:00:00",
                        "supporting_fact_ids": [f2],
                        "evidence_text": "stale",
                        "rationale": "stale",
                        "confidence": 0.9,
                        "namespace": "chat_a",
                    },
                    # clearly-stale revision for a *different* fact (f2) -> rejected
                    {
                        "operation": "trust_proposal",
                        "fact_id": f2,
                        "revision": "1999-01-01T00:00:00",
                        "supporting_fact_ids": [f1],
                        "evidence_text": "stale",
                        "rationale": "stale",
                        "confidence": 0.9,
                        "namespace": "chat_a",
                    },
                ]
            )

            class C:
                message = type("M", (), {"content": payload})()

            class R:
                choices = [C()]

            return R()

        monkeypatch.setattr(aux, "call_llm", fake_call_llm)

        result = review_memory(store, query="alpha", namespace="chat_a", use_llm=True)
        assert result.llm_calls == 1
        ops = {p.operation for p in result.validated}
        assert ops == {"trust_proposal", "duplicate_proposal"}, ops
        assert len(result.validated) == 2
        assert {p.fact_id for p in result.validated} == {f1}
        # stale revision + wrong namespace are rejected
        assert len(result.rejected) == 2

    def test_duplicate_proposal_is_valid_when_target_in_namespace(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        f1 = _add_fact(store, "alpha fact", "chat_a")
        f2 = _add_fact(store, "alpha fact two", "chat_a")  # matches query "alpha"
        rev1 = _revision(store, f1, "chat_a")

        def fake_call_llm(*a, **k):
            payload = json.dumps(
                [
                    {
                        "operation": "duplicate_proposal",
                        "fact_id": f1,
                        "revision": rev1,
                        "target_fact_id": f2,
                        "supporting_fact_ids": [],
                        "evidence_text": "same claim",
                        "rationale": "paraphrase",
                        "confidence": 0.7,
                        "namespace": "chat_a",
                    }
                ]
            )

            class C:
                message = type("M", (), {"content": payload})()

            class R:
                choices = [C()]

            return R()

        monkeypatch.setattr(aux, "call_llm", fake_call_llm)

        result = review_memory(store, query="alpha", namespace="chat_a", use_llm=True)
        assert len(result.validated) == 1
        assert result.validated[0].operation == "duplicate_proposal"
        assert result.validated[0].target_fact_id == f2


# ---------------------------------------------------------------------------
# apply_review_proposals() operator application
# ---------------------------------------------------------------------------


class TestApplyReviewProposals:
    def _ns(self, provider):
        return provider._namespace

    def test_review_disabled_when_gate_off(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=False)
        try:
            ns = self._ns(provider)
            result = provider.apply_review_proposals(
                [{"operation": "trust_proposal", "fact_id": 1, "revision": "r", "confidence": 0.8, "namespace": ns}],
                confirm=True,
            )
            assert result["error"] == "review_disabled"
        finally:
            provider.shutdown()

    def test_confirmation_required(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            result = provider.apply_review_proposals(
                [{"operation": "trust_proposal", "fact_id": 1, "revision": "r", "confidence": 0.8, "namespace": ns}],
                confirm=False,
            )
            assert result["error"] == "confirmation_required"
        finally:
            provider.shutdown()

    def test_memory_not_initialized(self, tmp_path):
        provider = HolographicMemoryProvider(
            config={"db_path": str(tmp_path / "none.db"), "hrr_dim": 32, "memory_review_enabled": "true"}
        )
        # not initialized -> _store is None
        result = provider.apply_review_proposals([], confirm=True)
        assert result["error"] == "memory_not_initialized"

    def test_trust_proposal_applied_with_bounded_delta(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns, trust_score=0.5)
            _set_trust(provider._store, f1, 0.5)
            rev = _revision(provider._store, f1, ns)
            before = provider._store.read(
                "SELECT trust_score FROM facts WHERE fact_id = ?", (f1,)
            )[0]["trust_score"]
            assert before == 0.5

            f2 = _add_fact(provider._store, "beta fact", ns, trust_score=0.5)
            # confidence 0.9 -> delta = (0.9-0.5)*2*0.2 = +0.08
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=rev,
                supporting_fact_ids=[f2],
                confidence=0.9,
            )

            result = provider.apply_review_proposals([raw], confirm=True)
            assert "error" not in result, result
            assert result["applied"] == 1, result
            detail = result["applied_details"][0]
            assert detail["fact_id"] == f1
            assert detail["status"] == "applied"
            expected_delta = (0.9 - 0.5) * 2.0 * MAX_TRUST_DELTA  # 0.08
            assert abs(detail["delta"] - expected_delta) < 1e-9

            after = provider._store.read(
                "SELECT trust_score FROM facts WHERE fact_id = ?", (f1,)
            )[0]["trust_score"]
            assert abs(after - (0.5 + expected_delta)) < 1e-9
        finally:
            provider.shutdown()

    def test_trust_proposal_delta_clamped_to_max(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns, trust_score=0.5)
            f2 = _add_fact(provider._store, "beta fact", ns, trust_score=0.5)
            rev = _revision(provider._store, f1, ns)
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=rev,
                supporting_fact_ids=[f2],
                confidence=1.0,  # -> delta would be +0.2 exactly at cap
            )
            result = provider.apply_review_proposals([raw], confirm=True)
            assert "error" not in result, result
            assert result["applied"] == 1, result
            detail = result["applied_details"][0]
            assert abs(detail["delta"] - MAX_TRUST_DELTA) < 1e-9

            after = provider._store.read(
                "SELECT trust_score FROM facts WHERE fact_id = ?", (f1,)
            )[0]["trust_score"]
            assert abs(after - (0.5 + MAX_TRUST_DELTA)) < 1e-9
        finally:
            provider.shutdown()

    def test_neutral_confidence_no_change(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns, trust_score=0.7)
            f2 = _add_fact(provider._store, "beta fact", ns, trust_score=0.5)
            rev = _revision(provider._store, f1, ns)
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=rev,
                supporting_fact_ids=[f2],
                confidence=0.5,  # neutral -> delta 0
            )
            result = provider.apply_review_proposals([raw], confirm=True)
            assert "error" not in result, result
            assert result["applied"] == 1
            assert result["applied_details"][0]["status"] == "no_change"
            after = provider._store.read(
                "SELECT trust_score FROM facts WHERE fact_id = ?", (f1,)
            )[0]["trust_score"]
            assert after == 0.7  # unchanged
        finally:
            provider.shutdown()

    def test_non_trust_ops_pending_not_applied(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns)
            f2 = _add_fact(provider._store, "beta fact", ns)
            rev = _revision(provider._store, f1, ns)
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=rev,
                operation="duplicate_proposal",
                target_fact_id=f2,
                confidence=0.8,
            )
            result = provider.apply_review_proposals([raw], confirm=True)
            assert result["applied"] == 0
            assert result["skipped"] == 1
            assert result["skipped_details"][0]["reason"].startswith("pending manual approval")
        finally:
            provider.shutdown()

    def test_invalid_proposal_skipped(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            raw = _raw_proposal(namespace=ns, fact_id=1, revision="stale", operation="bogus")
            result = provider.apply_review_proposals([raw], confirm=True)
            assert result["applied"] == 0
            assert result["skipped"] == 1
        finally:
            provider.shutdown()

    def test_stale_revision_rejected_on_apply(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns)
            f2 = _add_fact(provider._store, "beta fact", ns)
            # Force the DB revision to differ from the proposal revision.
            provider._store._conn.execute(
                "UPDATE facts SET updated_at = '2020-01-01T00:00:00' WHERE fact_id = ?", (f1,)
            )
            provider._store._conn.commit()
            old_rev = "2019-01-01T00:00:00"  # proposal's stale revision
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=old_rev,
                supporting_fact_ids=[f2],
                confidence=0.9,
            )
            result = provider.apply_review_proposals([raw], confirm=True)
            assert result["applied"] == 0
            assert result["skipped"] == 1
        finally:
            provider.shutdown()

    def test_cross_namespace_rejected_on_apply(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            ns = self._ns(provider)
            f1 = _add_fact(provider._store, "alpha fact", ns)
            # f2 lives in a *different* namespace (literal "other"), not in ns.
            f2 = _add_fact(provider._store, "beta fact", "other")
            rev = _revision(provider._store, f1, ns)
            raw = _raw_proposal(
                namespace=ns,
                fact_id=f1,
                revision=rev,
                operation="duplicate_proposal",
                target_fact_id=f2,
                confidence=0.8,
            )
            result = provider.apply_review_proposals([raw], confirm=True)
            assert result["applied"] == 0
            assert result["skipped"] == 1
        finally:
            provider.shutdown()

    def test_not_exposed_as_fact_store_action(self, tmp_path):
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            result = provider.handle_tool_call(
                "fact_store",
                {"action": "apply_review_proposals", "proposals": [], "confirm": True},
            )
            out = json.loads(result)
            assert out.get("error") == "Unknown action: apply_review_proposals"
        finally:
            provider.shutdown()

    def test_review_action_remains_read_only(self, tmp_path):
        """fact_store 'review' action returns proposals without writing."""
        provider = _make_provider(tmp_path, namespace="chat_a", review_enabled=True)
        try:
            before = provider._store._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            out = provider.handle_tool_call(
                "fact_store",
                {"action": "review", "query": "alpha"},
            )
            result = json.loads(out)
            assert result["status"] == "review_complete"
            assert result["dry_run"] is True
            after = provider._store._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            assert after == before
        finally:
            provider.shutdown()


# ---------------------------------------------------------------------------
# generate_review_proposals / validate_review_proposals helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_validate_review_proposals_split(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        rev = _revision(store, f1, "chat_a")
        valid_raw = _raw_proposal(
            namespace="chat_a", fact_id=f1, revision=rev, supporting_fact_ids=[f2], confidence=0.8
        )
        invalid_raw = _raw_proposal(namespace="chat_a", fact_id=1, revision="stale", operation="bogus")
        valid, rejected = validate_review_proposals(
            store, [valid_raw, invalid_raw], namespace="chat_a"
        )
        assert len(valid) == 1
        assert len(rejected) == 1
        assert rejected[0]["raw"] == invalid_raw

    def test_generate_review_proposals_returns_empty_on_no_candidates(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        called = []

        def fake(*a, **k):
            called.append(True)
            class C:
                message = type("M", (), {"content": "[]"})()
            class R:
                choices = [C()]
            return R()

        monkeypatch.setattr(aux, "call_llm", fake)
        raw, calls, tokens = generate_review_proposals(
            store=store,
            query="nothing",
            candidate_facts=[],
            namespace="chat_a",
        )
        assert raw == []
        assert calls == 0  # no candidates -> no LLM call
