"""Focused tests for the P4-B read-only LLM linking proposal engine
(plugins/memory/holographic/linking.py).

Covers the proposal schema, deterministic validation, namespace isolation,
candidate discovery, and read-only orchestration. All databases are isolated
temp SQLite (via tmp_path); nothing is persisted by propose_links itself.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic.linking import (
    ALLOWED_OPERATIONS,
    ALLOWLISTED_RELATIONSHIP_TYPES,
    LinkingProposal,
    LinkingResult,
    discover_candidates,
    propose_links,
    validate_proposal,
    validate_proposals,
)
from plugins.memory.holographic.store import MemoryStore

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(db_path=tmp_path / "linking.db", hrr_dim=32)
    yield s
    s.close()


def _add_fact(store, content, namespace, category="general", trust_score=0.8):
    fid = store.add_fact(content, category=category, namespace=namespace)
    store._conn.execute("UPDATE facts SET trust_score = ? WHERE fact_id = ?", (trust_score, fid))
    store._conn.commit()
    return int(fid)


def _add_entity(store, name, entity_type):
    cur = store._conn.execute("INSERT INTO entities (name, entity_type) VALUES (?, ?)", (name, entity_type))
    store._conn.commit()
    return int(cur.lastrowid)


def _link_fact_entity(store, fact_id, entity_id):
    store._conn.execute("INSERT INTO fact_entities (fact_id, entity_id) VALUES (?, ?)", (fact_id, entity_id))
    store._conn.commit()


def _raw_proposal(namespace="chat_a", **overrides):
    base = {
        "operation": "related_fact",
        "source_fact_id": 1,
        "target_fact_id": 2,
        "relationship_type": "uses",
        "supporting_fact_ids": [],
        "is_inferred": False,
        "confidence": 0.8,
        "explanation": "Fact one uses fact two.",
        "namespace": namespace,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# LinkingProposal schema
# ---------------------------------------------------------------------------


class TestLinkingProposalSchema:
    def test_valid_proposal(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        p = LinkingProposal(
            operation="related_fact",
            source_fact_id=f1,
            target_fact_id=f2,
            relationship_type="uses",
            confidence=0.8,
            explanation="x",
            namespace="chat_a",
        )
        assert p.operation == "related_fact"
        assert p.confidence == 0.8

    def test_empty_operation_rejected(self):
        with pytest.raises(ValueError, match="operation must not be empty"):
            LinkingProposal(operation="", source_fact_id=1, target_fact_id=2, namespace="n")

    def test_non_positive_source_rejected(self):
        with pytest.raises(ValueError, match="source_fact_id must be a positive integer"):
            LinkingProposal(operation="related_fact", source_fact_id=0, target_fact_id=2, namespace="n")

    def test_missing_target_rejected(self):
        with pytest.raises(ValueError, match="target_fact_id or target_entity_id must be set"):
            LinkingProposal(operation="related_fact", source_fact_id=1, namespace="n")

    def test_both_targets_rejected(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            LinkingProposal(
                operation="related_fact",
                source_fact_id=1,
                target_fact_id=2,
                target_entity_id=3,
                namespace="n",
            )

    def test_disallowed_relationship_type_rejected(self):
        with pytest.raises(ValueError, match="not allowlisted"):
            LinkingProposal(
                operation="supported_relationship",
                source_fact_id=1,
                target_fact_id=2,
                relationship_type="not_a_real_type",
                namespace="n",
            )

    def test_confidence_out_of_range_rejected(self):
        with pytest.raises(ValueError, match="confidence must be in"):
            LinkingProposal(
                operation="related_fact",
                source_fact_id=1,
                target_fact_id=2,
                confidence=1.5,
                namespace="n",
            )

    def test_empty_namespace_rejected(self):
        with pytest.raises(ValueError, match="namespace must not be empty"):
            LinkingProposal(operation="related_fact", source_fact_id=1, target_fact_id=2, namespace="")


# ---------------------------------------------------------------------------
# validate_proposal
# ---------------------------------------------------------------------------


class TestValidateProposal:
    def test_valid_proposal_passes(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2)
        p = validate_proposal(store, raw, namespace="chat_a")
        assert p is not None
        assert isinstance(p, LinkingProposal)
        assert p.operation == "related_fact"

    def test_unknown_operation_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f1, operation="not_an_operation")
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_nonexistent_source_fact_rejected(self, store):
        raw = _raw_proposal("chat_a", source_fact_id=99999, target_fact_id=99998)
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_nonexistent_target_fact_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=99998)
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_cross_namespace_fact_rejected(self, store):
        # Fact lives in chat_a; validating under chat_b must fail.
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_b", source_fact_id=f1, target_fact_id=f2)
        assert validate_proposal(store, raw, namespace="chat_b") is None

    def test_non_allowlisted_relationship_type_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2, relationship_type="invented_type")
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_circular_self_cite_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2, supporting_fact_ids=[f1])
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_same_entity_requires_target_entity(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f1, target_entity_id=None, operation="same_entity")
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_supported_relationship_requires_type(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2, operation="supported_relationship", relationship_type=None)
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_namespace_mismatch_on_raw_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2)
        raw["namespace"] = "other_namespace"
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_supporting_fact_missing_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2, supporting_fact_ids=[99999])
        assert validate_proposal(store, raw, namespace="chat_a") is None

    def test_too_many_supporting_facts_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2, supporting_fact_ids=list(range(1, 7)))
        assert validate_proposal(store, raw, namespace="chat_a") is None


# ---------------------------------------------------------------------------
# validate_proposals
# ---------------------------------------------------------------------------


class TestValidateProposals:
    def test_split_valid_and_rejected(self, store):
        f1 = _add_fact(store, "alpha", "chat_a")
        f2 = _add_fact(store, "beta", "chat_a")
        valid_raw = _raw_proposal("chat_a", source_fact_id=f1, target_fact_id=f2)
        bad_raw = _raw_proposal("chat_a", source_fact_id=99999, target_fact_id=99998)

        valid, rejected = validate_proposals(store, [valid_raw, bad_raw], namespace="chat_a")
        assert len(valid) == 1
        assert len(rejected) == 1
        assert rejected[0]["raw"] is bad_raw
        assert rejected[0]["reason"] == "failed deterministic validation"


# ---------------------------------------------------------------------------
# discover_candidates (namespace-scoped, read-only)
# ---------------------------------------------------------------------------


class TestDiscoverCandidates:
    def test_returns_active_facts_in_namespace(self, store):
        f1 = _add_fact(store, "alpha fact", "chat_a")
        f2 = _add_fact(store, "alpha fact too", "chat_a")
        facts, entities = discover_candidates(store, query="alpha", namespace="chat_a")
        ids = {int(f["fact_id"]) for f in facts}
        assert f1 in ids
        assert f2 in ids
        assert entities == []

    def test_excludes_other_namespace(self, store):
        _add_fact(store, "alpha fact", "chat_a")
        _add_fact(store, "beta fact", "chat_b")
        facts, _ = discover_candidates(store, query="alpha", namespace="chat_a")
        conn = store._conn
        ns_by_fid = {int(r[0]): (r[1] or "") for r in conn.execute("SELECT fact_id, namespace FROM facts")}
        for f in facts:
            assert ns_by_fid[int(f["fact_id"])] == "chat_a"

    def test_resolves_linked_entities(self, store):
        f1 = _add_fact(store, "alpha fact", "chat_a")
        e1 = _add_entity(store, "PostgreSQL", "database")
        _link_fact_entity(store, f1, e1)
        facts, entities = discover_candidates(store, query="alpha", namespace="chat_a", max_entities=5)
        assert any(int(e["entity_id"]) == e1 for e in entities)

    def test_bounded_by_max_facts(self, store):
        for i in range(25):
            _add_fact(store, f"fact number {i}", "chat_a")
        facts, _ = discover_candidates(store, query="fact", namespace="chat_a", max_facts=5)
        assert len(facts) <= 5


# ---------------------------------------------------------------------------
# propose_links orchestration (read-only, dry_run)
# ---------------------------------------------------------------------------


class TestProposeLinks:
    def test_dry_run_true_and_no_writes(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        f1 = _add_fact(store, "alpha fact", "chat_a")
        f2 = _add_fact(store, "beta fact", "chat_a")

        def fake_call_llm(*a, **k):
            payload = json.dumps(
                [
                    {
                        "operation": "related_fact",
                        "source_fact_id": f1,
                        "target_fact_id": f2,
                        "relationship_type": "uses",
                        "supporting_fact_ids": [],
                        "is_inferred": False,
                        "confidence": 0.8,
                        "explanation": "x",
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

        before_rel_count = store._conn.execute("SELECT COUNT(*) FROM entity_relationships").fetchone()[0]

        result = propose_links(store, query="alpha", namespace="chat_a", use_llm=True)

        assert isinstance(result, LinkingResult)
        assert result.dry_run is True
        assert result.namespace == "chat_a"
        after_rel_count = store._conn.execute("SELECT COUNT(*) FROM entity_relationships").fetchone()[0]
        assert after_rel_count == before_rel_count  # nothing persisted

    def test_llm_failure_degrades_gracefully(self, store, monkeypatch):
        import agent.auxiliary_client as aux

        _add_fact(store, "alpha fact", "chat_a")

        def boom(*a, **k):
            raise RuntimeError("model down")

        monkeypatch.setattr(aux, "call_llm", boom)

        result = propose_links(store, query="alpha", namespace="chat_a", use_llm=True)
        assert result.proposals == []  # no valid proposals from a failed model
        assert result.validated == []
        assert result.llm_calls == 0  # call_llm raised before a call was counted

    def test_use_llm_false_returns_no_proposals(self, store):
        result = propose_links(store, query="alpha", namespace="chat_a", use_llm=False)
        assert result.proposals == []
        assert result.validated == []
        assert result.llm_calls == 0

    def test_allowlisted_sets_nonempty(self):
        assert ALLOWLISTED_RELATIONSHIP_TYPES
        assert ALLOWED_OPERATIONS
        for t in ALLOWLISTED_RELATIONSHIP_TYPES:
            assert t in {"uses", "depends_on", "deployed_on", "implements", "supersedes", "related_to", "verified_by", "works_on"}
        for op in ALLOWED_OPERATIONS:
            assert op in {
                "same_entity",
                "related_fact",
                "supported_relationship",
                "potential_duplicate",
                "potential_contradiction",
                "missing_evidence",
            }
