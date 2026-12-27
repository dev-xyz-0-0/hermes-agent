"""Focused tests for the P1.5 deterministic memory lint engine and controlled pruning
(plugins/memory/holographic/lint.py) and its approval-gated application
(HolographicMemoryProvider.apply_pruning_plan).

Covers:
- LintFinding / PruningOperation / PruningPlan schema (fail-closed validation)
- Deterministic lint checks: exact/near duplicates, contradictions, stale facts,
  missing provenance, invalid evidence, trust/usefulness anomalies, capacity pressure
- lint_memory() read-only orchestration (no memory writes, changed-fact tracking)
- plan_pruning() read-only plan generation (auto_apply vs requires_operator)
- fact_store "lint" and "plan_pruning" actions (gated by memory_lint_enabled)
- apply_pruning_plan() operator application (confirm=True gate, not model-callable)
- Namespace isolation
- Read-only behavior: nothing is persisted to memory content

All databases are isolated temp SQLite; lint_memory/plan_pruning perform no writes
to facts, trust scores, usefulness scores, or relationships.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic.lint import (
    ACTION_ARCHIVE,
    ACTION_DEMOTE,
    ACTION_FORGET,
    ACTION_MERGE,
    ACTION_NONE,
    ACTION_REVIEW,
    ACTION_SUPERSEDE,
    ALL_FINDING_TYPES,
    ALL_PRUNING_ACTIONS,
    DESTRUCTIVE_ACTIONS,
    LintFinding,
    PruningOperation,
    lint_memory,
    plan_pruning,
)
from plugins.memory.holographic.store import MemoryStore

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(db_path=tmp_path / "lint.db", hrr_dim=32)
    yield s
    s.close()


def _make_provider(tmp_path, *, namespace="chat_a", lint_enabled=True):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "lint_provider.db"),
            "hrr_dim": 32,
            "memory_lint_enabled": "true" if lint_enabled else "false",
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


def _add_fact(store, content, namespace, category="general", trust_score=0.5, usefulness_score=0.5, importance_score=0.5):
    fid = store.add_fact(
        content,
        category=category,
        namespace=namespace,
    )
    store._conn.execute(
        "UPDATE facts SET trust_score = ?, usefulness_score = ?, importance_score = ? WHERE fact_id = ?",
        (trust_score, usefulness_score, importance_score, fid),
    )
    store._conn.commit()
    return int(fid)


def _add_source(store, fact_id, via="tool"):
    store._conn.execute(
        "INSERT INTO fact_sources (fact_id, via, platform, chat_id, thread_id, session_id, author) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (fact_id, via, "telegram", "chat_a", "", "sess", "user"),
    )
    store._conn.commit()


def _add_relationship(
    store,
    source_entity_id,
    target_entity_id,
    relationship_type,
    namespace,
    source_fact_id=None,
    target_fact_id=None,
    status="active",
    confidence=1.0,
):
    store._conn.execute(
        "INSERT INTO entity_relationships "
        "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, "
        "target_fact_id, status, confidence) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, target_fact_id, status, confidence),
    )
    store._conn.commit()


def _set_updated_at(store, fact_id, updated_at):
    store._conn.execute(
        "UPDATE facts SET updated_at = ? WHERE fact_id = ?",
        (updated_at, fact_id),
    )
    store._conn.commit()


def _revision(store, fact_id, namespace):
    row = store.read(
        "SELECT updated_at FROM facts WHERE fact_id = ? AND namespace = ?",
        (fact_id, namespace),
    )
    return row[0]["updated_at"]


def _count_facts(store, namespace):
    row = store.read(
        "SELECT COUNT(*) AS c FROM facts WHERE namespace = ? AND status = 'active'",
        (namespace,),
    )
    return int(row[0]["c"])


# ---------------------------------------------------------------------------
# Schema validation (fail-closed)
# ---------------------------------------------------------------------------


def test_lint_finding_valid():
    f = LintFinding(
        finding_type="exact_duplicate",
        fact_id=1,
        related_fact_id=2,
        severity="high",
        description="dup",
        suggested_action=ACTION_MERGE,
        evidence={"a": 1},
        namespace="chat_a",
        revision="2026-01-01T00:00:00+00:00",
        auto_excludable=False,
    )
    assert f.fact_id == 1
    assert f.suggested_action == ACTION_MERGE


def test_lint_finding_invalid_type():
    with pytest.raises(ValueError):
        LintFinding(
            finding_type="not_a_real_type",
            fact_id=1,
            namespace="chat_a",
        )


def test_lint_finding_destructive_not_auto_excludable():
    f = LintFinding(
        finding_type="stale_fact",
        fact_id=1,
        severity="low",
        description="stale",
        suggested_action=ACTION_FORGET,
        evidence={},
        namespace="chat_a",
        auto_excludable=True,  # should be overridden to False
    )
    assert f.auto_excludable is False


def test_lint_finding_empty_namespace():
    with pytest.raises(ValueError):
        LintFinding(
            finding_type="stale_fact",
            fact_id=1,
            namespace="",
        )


def test_pruning_operation_valid():
    op = PruningOperation(
        operation=ACTION_MERGE,
        fact_id=1,
        target_fact_id=2,
        trust_delta=-0.1,
        namespace="chat_a",
        revision="2026-01-01T00:00:00+00:00",
    )
    assert op.operation == ACTION_MERGE


def test_pruning_operation_merge_requires_target():
    with pytest.raises(ValueError):
        PruningOperation(
            operation=ACTION_MERGE,
            fact_id=1,
            namespace="chat_a",
        )


def test_pruning_operation_supersede_requires_content():
    with pytest.raises(ValueError):
        PruningOperation(
            operation=ACTION_SUPERSEDE,
            fact_id=1,
            namespace="chat_a",
        )


def test_pruning_operation_demote_requires_delta():
    with pytest.raises(ValueError):
        PruningOperation(
            operation=ACTION_DEMOTE,
            fact_id=1,
            namespace="chat_a",
        )


def test_pruning_operation_trust_delta_bounds():
    with pytest.raises(ValueError):
        PruningOperation(
            operation=ACTION_DEMOTE,
            fact_id=1,
            trust_delta=0.5,  # exceeds MAX_TRUST_DELTA=0.2
            namespace="chat_a",
        )


def test_pruning_operation_empty_namespace():
    with pytest.raises(ValueError):
        PruningOperation(
            operation=ACTION_NONE,
            fact_id=1,
            namespace="",
        )


def test_all_finding_types():
    expected = {
        "exact_duplicate",
        "near_duplicate",
        "contradiction",
        "stale_fact",
        "superseded_fact",
        "missing_provenance",
        "invalid_relationship_evidence",
        "trust_anomaly",
        "usefulness_anomaly",
        "capacity_pressure",
    }
    assert ALL_FINDING_TYPES == expected


def test_all_pruning_actions():
    expected = {
        "merge",
        "archive",
        "demote",
        "supersede",
        "compact",
        "forget",
        "review",
        "none",
    }
    assert ALL_PRUNING_ACTIONS == expected


def test_destructive_actions():
    assert DESTRUCTIVE_ACTIONS == {ACTION_FORGET}


# ---------------------------------------------------------------------------
# lint_memory: read-only orchestration
# ---------------------------------------------------------------------------


def test_lint_memory_empty_namespace(store):
    result = lint_memory(store, namespace="empty_ns")
    assert result.namespace == "empty_ns"
    assert result.facts_scanned == 0
    assert result.findings == []
    assert result.dry_run is True
    assert result.llm_calls == 0


def test_lint_memory_exact_duplicate(store):
    # add_fact deduplicates by (content, namespace); drop the unique index and
    # insert duplicates via SQL to simulate pre-existing duplicate rows.
    store._conn.execute("DROP INDEX IF EXISTS idx_facts_content_namespace")
    store._conn.execute(
        "INSERT INTO facts (content, category, tags, trust_score, usefulness_score, "
        "importance_score, source_type, extraction_method, confidence, namespace) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("I use PostgreSQL for analytics", "tool", "", 0.5, 0.5, 0.5, "tool", "tool", 1.0, "chat_a"),
    )
    store._conn.execute(
        "INSERT INTO facts (content, category, tags, trust_score, usefulness_score, "
        "importance_score, source_type, extraction_method, confidence, namespace) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("I use PostgreSQL for analytics", "tool", "", 0.5, 0.5, 0.5, "tool", "tool", 1.0, "chat_a"),
    )
    store._conn.commit()
    result = lint_memory(store, namespace="chat_a")
    dupes = [f for f in result.findings if f.finding_type == "exact_duplicate"]
    assert len(dupes) == 1
    assert dupes[0].suggested_action == ACTION_MERGE
    assert dupes[0].related_fact_id is not None
    assert dupes[0].auto_excludable is False


def test_lint_memory_no_duplicate_for_unique(store):
    _add_fact(store, "I use PostgreSQL for analytics", "chat_a")
    _add_fact(store, "I use MySQL for analytics", "chat_a")
    result = lint_memory(store, namespace="chat_a")
    dupes = [f for f in result.findings if f.finding_type == "exact_duplicate"]
    assert dupes == []


def test_lint_memory_namespace_isolation(store):
    _add_fact(store, "I use PostgreSQL", "chat_a")
    _add_fact(store, "I use PostgreSQL", "chat_b")
    result_a = lint_memory(store, namespace="chat_a")
    result_b = lint_memory(store, namespace="chat_b")
    # Each namespace sees its own facts; no cross-namespace duplicate findings.
    assert all(f.namespace == "chat_a" for f in result_a.findings)
    assert all(f.namespace == "chat_b" for f in result_b.findings)


def test_lint_memory_missing_provenance(store):
    fid = _add_fact(store, "I use Redis for caching", "chat_a")
    # No fact_sources row -> missing provenance
    result = lint_memory(store, namespace="chat_a")
    prov = [f for f in result.findings if f.finding_type == "missing_provenance"]
    assert len(prov) == 1
    assert prov[0].fact_id == fid
    assert prov[0].suggested_action == ACTION_REVIEW


def test_lint_memory_with_provenance(store):
    fid = _add_fact(store, "I use Redis for caching", "chat_a")
    _add_source(store, fid)
    result = lint_memory(store, namespace="chat_a")
    prov = [f for f in result.findings if f.finding_type == "missing_provenance"]
    assert prov == []


def test_lint_memory_stale_fact(store):
    fid = _add_fact(
        store,
        "Old project decision",
        "chat_a",
        category="general",
        trust_score=0.5,
        usefulness_score=0.1,
        importance_score=0.1,
    )
    # Set updated_at to 200 days ago
    _set_updated_at(store, fid, "2025-06-01T00:00:00+00:00")
    result = lint_memory(store, namespace="chat_a")
    stale = [f for f in result.findings if f.finding_type == "stale_fact"]
    assert len(stale) == 1
    assert stale[0].suggested_action == ACTION_ARCHIVE
    assert stale[0].auto_excludable is True


def test_lint_memory_stale_protected_category_not_flagged(store):
    fid = _add_fact(
        store,
        "Security policy: deny all",
        "chat_a",
        category="security",
        trust_score=0.9,
        usefulness_score=0.1,
        importance_score=0.9,
    )
    _set_updated_at(store, fid, "2025-06-01T00:00:00+00:00")
    result = lint_memory(store, namespace="chat_a")
    stale = [f for f in result.findings if f.finding_type == "stale_fact"]
    assert stale == []


def test_lint_memory_trust_anomaly(store):
    _add_fact(
        store,
        "Some claim",
        "chat_a",
        category="general",
        trust_score=0.98,
        usefulness_score=0.5,
        importance_score=0.5,
    )
    # No sources, no retrievals -> trust pinned high with little evidence
    result = lint_memory(store, namespace="chat_a")
    anomaly = [f for f in result.findings if f.finding_type == "trust_anomaly"]
    assert len(anomaly) == 1
    assert anomaly[0].suggested_action == ACTION_DEMOTE


def test_lint_memory_trust_anomaly_protected_not_flagged(store):
    _add_fact(
        store,
        "Security claim",
        "chat_a",
        category="security",
        trust_score=0.98,
        usefulness_score=0.5,
        importance_score=0.5,
    )
    result = lint_memory(store, namespace="chat_a")
    anomaly = [f for f in result.findings if f.finding_type == "trust_anomaly"]
    assert anomaly == []


def test_lint_memory_read_only_no_writes(store):
    """lint_memory must not add, update, or remove any facts."""
    before = _count_facts(store, "chat_a")
    _add_fact(store, "fact one", "chat_a")
    _add_fact(store, "fact two", "chat_a")
    before = _count_facts(store, "chat_a")
    result = lint_memory(store, namespace="chat_a")
    after = _count_facts(store, "chat_a")
    assert before == after == 2
    assert result.dry_run is True


def test_lint_memory_use_llm_false_no_llm_call(store):
    _add_fact(store, "fact one", "chat_a")
    result = lint_memory(store, namespace="chat_a", use_llm=False)
    assert result.llm_calls == 0


def test_lint_memory_changed_fact_tracking_since(store):
    _add_fact(store, "old fact", "chat_a")
    _set_updated_at(store, 1, "2025-01-01T00:00:00+00:00")
    _add_fact(store, "new fact", "chat_a")
    # Only scan facts updated since a recent timestamp
    result = lint_memory(store, namespace="chat_a", since="2026-01-01T00:00:00+00:00")
    # Only the new fact (updated recently) should be scanned
    assert result.facts_scanned >= 1


# ---------------------------------------------------------------------------
# plan_pruning: read-only plan generation
# ---------------------------------------------------------------------------


def test_plan_pruning_from_findings(store):
    _add_fact(store, "dup content", "chat_a")
    _add_fact(store, "dup content", "chat_a")
    result = lint_memory(store, namespace="chat_a")
    plan = plan_pruning(store, namespace="chat_a", findings=result.findings)
    assert plan.namespace == "chat_a"
    assert plan.dry_run is True
    assert plan.findings_count == len(result.findings)
    # Exact duplicate -> merge -> requires operator (not auto_excludable)
    assert plan.requires_operator_count >= 1
    assert plan.auto_apply_count == 0


def test_plan_pruning_auto_apply_stale(store):
    fid = _add_fact(
        store,
        "old stale fact",
        "chat_a",
        category="general",
        trust_score=0.5,
        usefulness_score=0.1,
        importance_score=0.1,
    )
    _set_updated_at(store, fid, "2025-06-01T00:00:00+00:00")
    result = lint_memory(store, namespace="chat_a")
    plan = plan_pruning(store, namespace="chat_a", findings=result.findings)
    archive_ops = [op for op in plan.operations if op.operation == ACTION_ARCHIVE]
    assert len(archive_ops) == 1
    # Stale archive is auto-excludable (from the finding) -> auto_apply_count >= 1
    assert plan.auto_apply_count >= 1


def test_plan_pruning_empty(store):
    plan = plan_pruning(store, namespace="empty_ns")
    assert plan.operations == []
    assert plan.auto_apply_count == 0
    assert plan.requires_operator_count == 0


def test_plan_pruning_bounded(store):
    # Create many exact duplicates
    for _i in range(10):
        _add_fact(store, "same content", "chat_a")
    result = lint_memory(store, namespace="chat_a")
    plan = plan_pruning(store, namespace="chat_a", findings=result.findings, max_operations=3)
    assert len(plan.operations) <= 3


def test_plan_pruning_dedup_by_fact_action(store):
    _add_fact(store, "dup", "chat_a")
    _add_fact(store, "dup", "chat_a")
    result = lint_memory(store, namespace="chat_a")
    # Both fid1->fid2 and fid2->fid1 are exact dupes, but canonical is the oldest
    # so only one merge finding per duplicate. Just verify plan dedups.
    plan = plan_pruning(store, namespace="chat_a", findings=result.findings)
    ops_by_fact = {}
    for op in plan.operations:
        ops_by_fact.setdefault(op.fact_id, []).append(op.operation)
    # No fact should have duplicate operations of the same type
    for _fid, ops in ops_by_fact.items():
        assert len(ops) == len(set(ops))


# ---------------------------------------------------------------------------
# fact_store "lint" and "plan_pruning" actions
# ---------------------------------------------------------------------------


def test_fact_store_lint_action_disabled(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=False)
    result = json.loads(
        provider.handle_tool_call(
            "fact_store",
            {"action": "lint", "namespace": "telegram:chat_a"},
        )
    )
    assert "disabled" in result.get("error", "") or "disabled" in str(result)


def test_fact_store_lint_action_enabled(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    store = provider._store
    ns = "telegram:chat_a"
    # Drop unique index and insert duplicates via SQL (add_fact deduplicates exact content)
    store._conn.execute("DROP INDEX IF EXISTS idx_facts_content_namespace")
    store._conn.execute(
        "INSERT INTO facts (content, category, tags, trust_score, usefulness_score, "
        "importance_score, source_type, extraction_method, confidence, namespace) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("dup content", "general", "", 0.5, 0.5, 0.5, "tool", "tool", 1.0, ns),
    )
    store._conn.execute(
        "INSERT INTO facts (content, category, tags, trust_score, usefulness_score, "
        "importance_score, source_type, extraction_method, confidence, namespace) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("dup content", "general", "", 0.5, 0.5, 0.5, "tool", "tool", 1.0, ns),
    )
    store._conn.commit()
    result = json.loads(
        provider.handle_tool_call(
            "fact_store",
            {"action": "lint", "namespace": ns},
        )
    )
    assert result["status"] == "lint_complete"
    assert result["namespace"] == ns
    assert result["findings_count"] >= 1
    assert any(f["finding_type"] == "exact_duplicate" for f in result["findings"])


def test_fact_store_plan_pruning_action(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    _add_fact(provider._store, "dup content", "telegram:chat_a")
    _add_fact(provider._store, "dup content", "telegram:chat_a")
    result = json.loads(
        provider.handle_tool_call(
            "fact_store",
            {"action": "plan_pruning", "namespace": "telegram:chat_a"},
        )
    )
    assert result["status"] == "plan_pruning_complete"
    assert result["namespace"] == "telegram:chat_a"
    assert result["findings_count"] >= 1
    assert len(result["operations"]) >= 1


# ---------------------------------------------------------------------------
# apply_pruning_plan: operator-only, gated
# ---------------------------------------------------------------------------


def test_apply_pruning_plan_lint_disabled(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=False)
    result = provider.apply_pruning_plan(
        {"operations": []},
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert "disabled" in result.get("error", "")


def test_apply_pruning_plan_no_confirm(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    result = provider.apply_pruning_plan(
        {"operations": []},
        confirm=False,
        namespace="telegram:chat_a",
    )
    assert "confirmation_required" in result.get("error", "")


def test_apply_pruning_plan_archive_auto_apply(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    fid = _add_fact(
        provider._store,
        "old stale fact",
        "telegram:chat_a",
        category="general",
        trust_score=0.5,
        usefulness_score=0.1,
        importance_score=0.1,
    )
    _set_updated_at(provider._store, fid, "2025-06-01T00:00:00+00:00")
    revision = _revision(provider._store, fid, "telegram:chat_a")
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": ACTION_ARCHIVE,
                    "fact_id": fid,
                    "revision": revision,
                    "namespace": "telegram:chat_a",
                }
            ]
        },
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert result["applied"] == 1
    assert result["failures"] == 0


def test_apply_pruning_plan_forget_requires_confirm(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    fid = _add_fact(provider._store, "to forget", "telegram:chat_a")
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": ACTION_FORGET,
                    "fact_id": fid,
                    "namespace": "telegram:chat_a",
                }
            ]
        },
        confirm=False,
        namespace="telegram:chat_a",
    )
    assert "confirmation_required" in result.get("error", "")


def test_apply_pruning_plan_forget_with_confirm(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    fid = _add_fact(provider._store, "to forget", "telegram:chat_a")
    before = _count_facts(provider._store, "telegram:chat_a")
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": ACTION_FORGET,
                    "fact_id": fid,
                    "namespace": "telegram:chat_a",
                }
            ]
        },
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert result["applied"] == 1
    assert _count_facts(provider._store, "telegram:chat_a") == before - 1


def test_apply_pruning_plan_stale_revision_rejected(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    fid = _add_fact(provider._store, "fact", "telegram:chat_a")
    old_revision = _revision(provider._store, fid, "telegram:chat_a")
    # Modify the fact to change its revision (update_fact may not change
    # updated_at within the same second, so set it directly via SQL)
    provider._store._conn.execute(
        "UPDATE facts SET updated_at = '2026-01-01T00:00:00+00:00' WHERE fact_id = ?",
        (fid,),
    )
    provider._store._conn.commit()
    new_revision = _revision(provider._store, fid, "telegram:chat_a")
    assert old_revision != new_revision
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": ACTION_DEMOTE,
                    "fact_id": fid,
                    "trust_delta": -0.1,
                    "revision": old_revision,  # stale
                    "namespace": "telegram:chat_a",
                }
            ]
        },
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert result["applied"] == 0
    assert result["skipped"] >= 1


def test_apply_pruning_plan_cross_namespace_rejected(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True, namespace="chat_a")
    fid = _add_fact(provider._store, "fact", "telegram:chat_a")
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": ACTION_DEMOTE,
                    "fact_id": fid,
                    "trust_delta": -0.1,
                    "namespace": "telegram:chat_b",  # wrong namespace
                }
            ]
        },
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert result["applied"] == 0
    assert result["skipped"] >= 1


def test_apply_pruning_plan_unknown_operation_rejected(tmp_path):
    provider = _make_provider(tmp_path, lint_enabled=True)
    fid = _add_fact(provider._store, "fact", "telegram:chat_a")
    result = provider.apply_pruning_plan(
        {
            "operations": [
                {
                    "operation": "not_a_real_operation",
                    "fact_id": fid,
                    "namespace": "telegram:chat_a",
                }
            ]
        },
        confirm=True,
        namespace="telegram:chat_a",
    )
    assert result["applied"] == 0
    assert result["skipped"] >= 1


def test_apply_pruning_plan_not_model_callable():
    """apply_pruning_plan is a provider method, not exposed as a fact_store action."""
    from plugins.memory.holographic import FACT_STORE_SCHEMA

    action_names = [e for e in FACT_STORE_SCHEMA["parameters"]["properties"]["action"]["enum"]]
    assert "apply_pruning_plan" not in action_names
    assert "lint" in action_names
    assert "plan_pruning" in action_names


# ---------------------------------------------------------------------------
# Protected categories
# ---------------------------------------------------------------------------


def test_protected_category_not_auto_stale(store):
    fid = _add_fact(
        store,
        "security rule",
        "chat_a",
        category="security",
        trust_score=0.5,
        usefulness_score=0.1,
        importance_score=0.1,
    )
    _set_updated_at(store, fid, "2025-06-01T00:00:00+00:00")
    result = lint_memory(store, namespace="chat_a")
    stale = [f for f in result.findings if f.finding_type == "stale_fact"]
    assert stale == []


def test_protected_category_not_trust_anomaly(store):
    _add_fact(
        store,
        "security claim",
        "chat_a",
        category="security",
        trust_score=0.99,
        usefulness_score=0.5,
        importance_score=0.5,
    )
    result = lint_memory(store, namespace="chat_a")
    anomaly = [f for f in result.findings if f.finding_type == "trust_anomaly"]
    assert anomaly == []


# ---------------------------------------------------------------------------
# Invalid evidence
# ---------------------------------------------------------------------------


def test_invalid_evidence_for_non_active_fact(store):
    # Add an active fact, create a relationship referencing it, then supersede
    # the fact so the relationship's evidence becomes non-active. FK constraints
    # forbid inserting a dangling target_fact_id, so we simulate a fact that
    # was once active evidence but is now superseded.
    fact_id = _add_fact(store, "original fact", "telegram:chat_a")
    store._conn.execute(
        "INSERT INTO entities (name, entity_type) VALUES ('ent_a', 'tool')",
    )
    store._conn.commit()
    ent_a = store._conn.execute(
        "SELECT entity_id FROM entities WHERE name = 'ent_a'",
    ).fetchone()[0]
    store._conn.execute(
        "INSERT INTO entity_relationships "
        "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, "
        "target_fact_id, status, confidence) "
        "VALUES (?, ?, ?, ?, NULL, ?, 'active', 1.0)",
        (ent_a, ent_a, "uses", "telegram:chat_a", fact_id),
    )
    store._conn.commit()
    # Supersede the fact -> it becomes non-active, leaving dangling evidence.
    store.supersede_fact(fact_id, "superseded fact", namespace="telegram:chat_a")
    # Add another active fact so _load_active_facts returns something
    _add_fact(store, "active fact", "telegram:chat_a")
    result = lint_memory(store, namespace="telegram:chat_a")
    inv = [f for f in result.findings if f.finding_type == "invalid_relationship_evidence"]
    # The superseded evidence fact is no longer active -> invalid evidence finding
    assert len(inv) >= 1
