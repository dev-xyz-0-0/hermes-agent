"""P0.3C.1 mutation authorization and target-status regressions."""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic.store import (
    FACT_UNAVAILABLE_MESSAGE,
    FactUnavailableError,
    MemoryStore,
)

# Reuse P0.3B canonical snapshots so rejected mutations leave every
# authoritative and derived table bit-identical.
from tests.plugins.memory.test_holographic_mutation_atomicity import (
    _assert_contexts_clean,
    _snapshot,
)


_UNAVAILABLE = {"error": FACT_UNAVAILABLE_MESSAGE}


@pytest.fixture
def store(tmp_path):
    instance = MemoryStore(tmp_path / "auth.db", hrr_dim=32)
    yield instance
    instance.close()


def _provider(
    tmp_path,
    *,
    db_name: str,
    platform: str = "cli",
    chat_id: str | None = None,
    thread_id: str | None = None,
    **config_overrides,
):
    config = {
        "db_path": str(tmp_path / db_name),
        "hrr_dim": 32,
        "auto_recall": False,
        "auto_capture": False,
    }
    config.update(config_overrides)
    provider = HolographicMemoryProvider(config=config)
    init_kwargs = {
        "session_id": "p03c1",
        "platform": platform,
        "hermes_home": str(tmp_path),
    }
    if chat_id is not None:
        init_kwargs["chat_id"] = chat_id
    if thread_id is not None:
        init_kwargs["thread_id"] = thread_id
    provider.initialize(**init_kwargs)
    return provider


def _seed_two_namespaces(store: MemoryStore):
    own = store.add_fact('Active "Own Entity" lives here.', namespace="ns-a")
    foreign = store.add_fact('Active "Foreign Entity" lives elsewhere.', namespace="ns-b")
    old = store.add_fact("Historical value before correction.", namespace="ns-a")
    replacement = store.supersede_fact(
        old,
        "Current value after correction.",
        namespace="ns-a",
    )
    return {
        "own": own,
        "foreign": foreign,
        "superseded": old,
        "replacement": replacement,
    }


# ---------------------------------------------------------------------------
# Store-level authorization
# ---------------------------------------------------------------------------


def test_update_rejects_foreign_namespace_and_leaves_snapshot(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError, match=FACT_UNAVAILABLE_MESSAGE):
        store.update_fact(ids["foreign"], content="hacked", namespace="ns-a")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_update_rejects_superseded_target_without_reactivation(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError, match=FACT_UNAVAILABLE_MESSAGE):
        store.update_fact(
            ids["superseded"],
            content="reactivated history",
            namespace="ns-a",
        )

    after = _snapshot(store)
    assert after == before
    row = store.read(
        "SELECT status, content FROM facts WHERE fact_id = ?",
        (ids["superseded"],),
    )[0]
    assert row["status"] == "superseded"
    assert row["content"] == "Historical value before correction."
    _assert_contexts_clean(store)


def test_supersede_rejects_inactive_and_foreign_targets(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError):
        store.supersede_fact(
            ids["superseded"],
            "Another rewrite of history.",
            namespace="ns-a",
        )
    with pytest.raises(FactUnavailableError):
        store.supersede_fact(
            ids["foreign"],
            "Cross-namespace supersede.",
            namespace="ns-a",
        )

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_ordinary_remove_rejects_superseded_but_historical_forget_works(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError):
        store.remove_fact(ids["superseded"], namespace="ns-a", tombstone=True)

    assert _snapshot(store) == before
    _assert_contexts_clean(store)

    # Explicit namespace-scoped historical forgetting is preserved.
    assert (
        store.remove_fact(
            ids["superseded"],
            namespace="ns-a",
            tombstone=True,
            historical=True,
        )
        is True
    )
    remaining = store.read(
        "SELECT fact_id, status FROM facts WHERE namespace = ? ORDER BY fact_id",
        ("ns-a",),
    )
    assert {row["fact_id"] for row in remaining} == {ids["own"], ids["replacement"]}
    assert all(row["status"] == "active" for row in remaining)
    tomb = store.read(
        "SELECT content_hash FROM forgotten_facts WHERE namespace = ?",
        ("ns-a",),
    )
    assert len(tomb) == 1
    # Historical forget still cannot cross namespaces.
    with pytest.raises(FactUnavailableError):
        store.remove_fact(
            ids["foreign"],
            namespace="ns-a",
            tombstone=True,
            historical=True,
        )
    _assert_contexts_clean(store)


def test_historical_forget_requires_namespace(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError):
        store.remove_fact(ids["superseded"], tombstone=True, historical=True)

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_add_rejects_duplicate_against_superseded_history(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)
    historical = store.read(
        "SELECT content FROM facts WHERE fact_id = ?",
        (ids["superseded"],),
    )[0]["content"]

    with pytest.raises(FactUnavailableError):
        store.add_fact(historical, namespace="ns-a")

    assert _snapshot(store) == before
    # Active duplicate still returns the existing id without mutation.
    active_id = store.add_fact(
        'Active "Own Entity" lives here.',
        namespace="ns-a",
    )
    assert active_id == ids["own"]
    assert len(store.read("SELECT * FROM facts WHERE namespace = ?", ("ns-a",))) == 3
    _assert_contexts_clean(store)


def test_feedback_rejects_inactive_and_foreign_targets(store):
    ids = _seed_two_namespaces(store)
    before = _snapshot(store)

    with pytest.raises(FactUnavailableError):
        store.record_feedback(ids["superseded"], helpful=True, namespace="ns-a")
    with pytest.raises(FactUnavailableError):
        store.record_feedback(ids["foreign"], helpful=True, namespace="ns-a")
    with pytest.raises(FactUnavailableError):
        store.record_feedback(999999, helpful=False, namespace="ns-a")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_missing_and_unauthorized_mutations_raise_identical_message(store):
    ids = _seed_two_namespaces(store)
    messages = []
    for call in (
        lambda: store.update_fact(999999, content="x", namespace="ns-a"),
        lambda: store.update_fact(ids["foreign"], content="x", namespace="ns-a"),
        lambda: store.update_fact(ids["superseded"], content="x", namespace="ns-a"),
        lambda: store.remove_fact(999999, namespace="ns-a"),
        lambda: store.record_feedback(ids["foreign"], True, namespace="ns-a"),
    ):
        with pytest.raises(FactUnavailableError) as excinfo:
            call()
        messages.append(str(excinfo.value))

    assert set(messages) == {FACT_UNAVAILABLE_MESSAGE}


# ---------------------------------------------------------------------------
# Provider-level authorization (tool surface)
# ---------------------------------------------------------------------------


def test_provider_update_remove_feedback_indistinguishable_unavailable(tmp_path):
    owner = _provider(tmp_path, db_name="owner.db", platform="slack", chat_id="owner")
    other = _provider(
        tmp_path,
        db_name="owner.db",  # same file, different namespace
        platform="slack",
        chat_id="other",
    )
    try:
        own_id = owner._store.add_fact("Owner active fact.", namespace=owner._namespace)
        other_id = other._store.add_fact("Other active fact.", namespace=other._namespace)
        hist = owner._store.add_fact("Owner history fact.", namespace=owner._namespace)
        owner._store.supersede_fact(
            hist,
            "Owner replacement fact.",
            namespace=owner._namespace,
        )
        before = _snapshot(owner._store)

        missing = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "update", "fact_id": 999999, "content": "x"},
            )
        )
        cross = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "update", "fact_id": other_id, "content": "hacked"},
            )
        )
        inactive = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "update", "fact_id": hist, "content": "revive"},
            )
        )
        remove_cross = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "remove", "fact_id": other_id},
            )
        )
        feedback_cross = json.loads(
            owner.handle_tool_call(
                "fact_feedback",
                {"action": "helpful", "fact_id": other_id},
            )
        )
        get_cross = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": other_id},
            )
        )

        assert missing == cross == inactive == remove_cross == feedback_cross == get_cross == _UNAVAILABLE
        assert _snapshot(owner._store) == before
        assert owner._store.get_fact(own_id, namespace=owner._namespace) is not None
        assert other._store.get_fact(other_id, namespace=other._namespace) is not None
        _assert_contexts_clean(owner._store)
    finally:
        owner.shutdown()
        other.shutdown()


def test_shared_memory_read_does_not_grant_mutation(tmp_path):
    shared_db = tmp_path / "shared.db"
    publisher = HolographicMemoryProvider(
        config={
            "db_path": str(shared_db),
            "hrr_dim": 32,
            "shared_memory_enabled": True,
            "shared_memory_categories": "project",
            "auto_capture": False,
            "auto_recall": False,
        }
    )
    reader = HolographicMemoryProvider(
        config={
            "db_path": str(shared_db),
            "hrr_dim": 32,
            "shared_memory_enabled": True,
            "shared_memory_categories": "project",
            "auto_capture": False,
            "auto_recall": False,
        }
    )
    publisher.initialize(
        session_id="pub",
        platform="slack",
        chat_id="publisher",
        hermes_home=str(tmp_path),
    )
    reader.initialize(
        session_id="rdr",
        platform="slack",
        chat_id="reader",
        hermes_home=str(tmp_path),
    )
    try:
        own_id = publisher._store.add_fact(
            "Public runbook step one.",
            category="project",
            namespace=publisher._namespace,
        )
        share = json.loads(
            publisher.handle_tool_call(
                "fact_store",
                {"action": "share", "fact_id": own_id},
            )
        )
        shared_id = share["shared_fact_id"]
        before = _snapshot(publisher._store)

        # Reader may GET the shared fact (allowlisted category).
        got = json.loads(
            reader.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": shared_id},
            )
        )
        assert got["fact"]["content"] == "Public runbook step one."
        assert got["fact"]["shared"] is True

        # Shared-read permission must not authorize update/remove/feedback/share
        # against the shared row or the publisher's private original.
        for action_args in (
            {"action": "update", "fact_id": shared_id, "content": "tampered shared"},
            {"action": "remove", "fact_id": shared_id},
            {"action": "share", "fact_id": shared_id},
            {"action": "update", "fact_id": own_id, "content": "tampered private"},
            {"action": "remove", "fact_id": own_id},
        ):
            result = json.loads(reader.handle_tool_call("fact_store", action_args))
            assert result == _UNAVAILABLE, action_args

        feedback = json.loads(
            reader.handle_tool_call(
                "fact_feedback",
                {"action": "helpful", "fact_id": shared_id},
            )
        )
        assert feedback == _UNAVAILABLE

        assert _snapshot(publisher._store) == before
        assert publisher._store.get_fact(shared_id, namespace="__shared__") is not None
        assert publisher._store.get_fact(own_id, namespace=publisher._namespace) is not None
        _assert_contexts_clean(publisher._store)
        _assert_contexts_clean(reader._store)
    finally:
        publisher.shutdown()
        reader.shutdown()


def test_share_rejects_superseded_and_foreign_targets(tmp_path):
    shared_db = tmp_path / "share-auth.db"
    owner = HolographicMemoryProvider(
        config={
            "db_path": str(shared_db),
            "hrr_dim": 32,
            "shared_memory_enabled": True,
            "shared_memory_categories": "project",
            "auto_capture": False,
        }
    )
    other = HolographicMemoryProvider(
        config={
            "db_path": str(shared_db),
            "hrr_dim": 32,
            "shared_memory_enabled": True,
            "shared_memory_categories": "project",
            "auto_capture": False,
        }
    )
    owner.initialize(
        session_id="o",
        platform="slack",
        chat_id="owner",
        hermes_home=str(tmp_path),
    )
    other.initialize(
        session_id="x",
        platform="slack",
        chat_id="other",
        hermes_home=str(tmp_path),
    )
    try:
        active = owner._store.add_fact(
            "Shareable project note.",
            category="project",
            namespace=owner._namespace,
        )
        hist = owner._store.add_fact(
            "Old project note.",
            category="project",
            namespace=owner._namespace,
        )
        owner._store.supersede_fact(
            hist,
            "New project note.",
            category="project",
            namespace=owner._namespace,
        )
        foreign = other._store.add_fact(
            "Other project note.",
            category="project",
            namespace=other._namespace,
        )
        before = _snapshot(owner._store)

        for fact_id in (hist, foreign, 999999):
            result = json.loads(
                owner.handle_tool_call(
                    "fact_store",
                    {"action": "share", "fact_id": fact_id},
                )
            )
            assert result == _UNAVAILABLE

        assert _snapshot(owner._store) == before
        # Legitimate share of an active own fact still works.
        ok = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "share", "fact_id": active},
            )
        )
        assert "shared_fact_id" in ok
        _assert_contexts_clean(owner._store)
    finally:
        owner.shutdown()
        other.shutdown()


def test_unresolved_identity_fails_closed_without_global_fallback(tmp_path):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "blocked.db"),
            "hrr_dim": 32,
            "profile_isolation": True,
            "auto_capture": False,
        }
    )
    # Multi-tenant platform without chat_id -> isolation blocked.
    provider.initialize(
        session_id="blocked",
        platform="telegram",
        hermes_home=str(tmp_path),
    )
    try:
        assert provider._isolation_blocked is True
        assert provider._namespace == ""
        before = _snapshot(provider._store)

        err = provider.handle_tool_call(
            "fact_store",
            {"action": "add", "content": "must not land globally"},
        )
        payload = json.loads(err)
        assert "error" in payload
        assert "failing closed" in payload["error"].lower() or "identity" in payload["error"].lower()

        feedback = json.loads(
            provider.handle_tool_call(
                "fact_feedback",
                {"action": "helpful", "fact_id": 1},
            )
        )
        assert "error" in feedback

        assert _snapshot(provider._store) == before
        assert provider._store.read("SELECT * FROM facts") == []
        _assert_contexts_clean(provider._store)
    finally:
        provider.shutdown()


def test_toctou_authorization_rechecks_inside_writer_transaction(tmp_path):
    """A second connection cannot apply feedback after the target is superseded.

    Uses two MemoryStore handles on one file so SQLite writer locks serialize
    the race without deadlocking a single-process RLock. Authorization for
    feedback is inside transaction()+BEGIN IMMEDIATE, so after supersede
    commits the second writer either sees status!='active' and raises, or
    (if it ordered first) applies feedback while still active — never a
    trust write against an already-superseded row mid-flight.
    """
    db_path = tmp_path / "toctou.db"
    writer_a = MemoryStore(db_path, hrr_dim=32)
    writer_b = MemoryStore(db_path, hrr_dim=32)
    try:
        fact_id = writer_a.add_fact("Target for feedback race.", namespace="ns")
        baseline = writer_a.read(
            "SELECT trust_score, helpful_count, status FROM facts WHERE fact_id = ?",
            (fact_id,),
        )[0]
        assert baseline["status"] == "active"

        # Simulate TOCTOU: outside any transaction a stale read sees active,
        # then the owner supersedes before the feedback write begins.
        stale = writer_b.read(
            "SELECT status FROM facts WHERE fact_id = ? AND namespace = ?",
            (fact_id, "ns"),
        )[0]
        assert stale["status"] == "active"

        writer_a.supersede_fact(
            fact_id,
            "Replacement wins the race.",
            namespace="ns",
        )

        with pytest.raises(FactUnavailableError):
            writer_b.record_feedback(fact_id, helpful=True, namespace="ns")

        final = writer_a.read(
            "SELECT fact_id, status, trust_score, helpful_count, content FROM facts ORDER BY fact_id",
        )
        superseded = [r for r in final if r["status"] == "superseded"]
        active = [r for r in final if r["status"] == "active"]
        assert len(superseded) == 1 and superseded[0]["fact_id"] == fact_id
        assert superseded[0]["trust_score"] == baseline["trust_score"]
        assert superseded[0]["helpful_count"] == baseline["helpful_count"]
        assert len(active) == 1
        assert active[0]["content"] == "Replacement wins the race."
        assert active[0]["helpful_count"] == 0
        _assert_contexts_clean(writer_a)
        _assert_contexts_clean(writer_b)
    finally:
        writer_a.close()
        writer_b.close()


def test_rejected_provider_mutations_leave_derived_tables_unchanged(tmp_path):
    provider = _provider(tmp_path, db_name="derived.db", platform="cli")
    try:
        store = provider._store
        assert store is not None
        active = store.add_fact('"Alpha Entity" works with "Beta Entity".', namespace="")
        old = store.add_fact("Original schedule is Monday.", namespace="")
        store.supersede_fact(old, "Updated schedule is Tuesday.", namespace="")
        store.record_source(active, via="seed")
        before = _snapshot(store)

        for args in (
            {"action": "update", "fact_id": old, "content": "should not apply"},
            {"action": "remove", "fact_id": old},
            {"action": "update", "fact_id": 424242, "content": "missing"},
            {"action": "remove", "fact_id": 424242},
        ):
            result = json.loads(provider.handle_tool_call("fact_store", args))
            assert result == _UNAVAILABLE

        fb = json.loads(
            provider.handle_tool_call(
                "fact_feedback",
                {"action": "unhelpful", "fact_id": old},
            )
        )
        assert fb == _UNAVAILABLE

        assert _snapshot(store) == before
        assert store.read("PRAGMA foreign_key_check") == []
        _assert_contexts_clean(store)
    finally:
        provider.shutdown()
