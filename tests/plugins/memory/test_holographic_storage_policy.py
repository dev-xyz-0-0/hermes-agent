"""Boundary coverage for the centralized Holographic storage policy."""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic import (
    HolographicMemoryProvider,
    capture,
    consolidation,
    preview_capture,
)
from plugins.memory.holographic import holographic as hrr
from plugins.memory.holographic.batch import (
    STATUS_REJECTED,
    SourceContext,
    ingest_candidates_batch,
)
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.storage_policy import (
    MAX_ATOMIC_FACT_CHARS,
    MAX_ATOMIC_FACT_UTF8_BYTES,
    AtomicFactValidationError,
    validate_atomic_fact,
)
from plugins.memory.holographic.store import MemoryStore


def _ascii_fact(length: int) -> str:
    prefix = "Atomic fact: "
    return prefix + ("x" * (length - len(prefix)))


def _spaced_fact(length: int) -> str:
    value = ("Atomic fact " + ("x " * length))[:length]
    if value[-1].isspace():
        value = f"{value[:-1]}x"
    return value


def _derived_snapshot(store: MemoryStore) -> dict[str, list[tuple]]:
    queries = {
        "facts": (
            "SELECT fact_id, content, category, tags, trust_score, status, superseded_by, hrr_vector, namespace FROM facts ORDER BY fact_id"
        ),
        "fts": "SELECT rowid, content, tags FROM facts_fts ORDER BY rowid",
        "entities": "SELECT entity_id, name, aliases FROM entities ORDER BY entity_id",
        "links": "SELECT fact_id, entity_id FROM fact_entities ORDER BY fact_id, entity_id",
        "banks": ("SELECT bank_name, vector, dim, fact_count FROM memory_banks ORDER BY bank_name"),
        "sources": ("SELECT fact_id, via, platform, chat_id, thread_id, session_id, author FROM fact_sources ORDER BY source_id"),
        "tombstones": ("SELECT content_hash, namespace, forgotten_at FROM forgotten_facts ORDER BY content_hash, namespace"),
    }
    return {name: [tuple(row) for row in store.read(sql)] for name, sql in queries.items()}


def _unsafe_boundary_fact() -> str:
    credential = "api key: sk-proj-abc123def456ghi789jkl012"
    prefix = ("safe research finding words " * 400)[: MAX_ATOMIC_FACT_CHARS - len(credential)]
    value = prefix + credential
    assert len(value) == MAX_ATOMIC_FACT_CHARS
    return value


def _full_content_fact() -> str:
    prefix = (
        'Unicode café é and "Boundary Entity".\n'
        "EVM 0x1234567890abcdef1234567890abcdef12345678\n"
        "Path /srv/hermes/projects/config.yaml\n"
        "Command uv run pytest tests/plugins/memory -q\n"
    )
    filler = ("lossless research finding words " * 400)[: MAX_ATOMIC_FACT_CHARS - len(prefix)]
    value = prefix + filler
    if value[-1].isspace():
        value = f"{value[:-1]}x"
    assert len(value) == MAX_ATOMIC_FACT_CHARS
    return value


def _database_snapshot(store: MemoryStore) -> tuple[int, str]:
    return store._conn.total_changes, "\n".join(store._conn.iterdump())


def test_policy_accepts_exact_character_and_utf8_boundaries():
    ascii_content = _ascii_fact(MAX_ATOMIC_FACT_CHARS)
    unicode_content = "🧠" * MAX_ATOMIC_FACT_CHARS

    assert validate_atomic_fact(ascii_content) == ascii_content
    assert validate_atomic_fact(unicode_content) == unicode_content
    assert len(unicode_content.encode("utf-8")) == MAX_ATOMIC_FACT_UTF8_BYTES


def test_policy_rejects_character_and_utf8_overflow_without_truncation():
    with pytest.raises(AtomicFactValidationError, match="8193 characters") as chars:
        validate_atomic_fact(_ascii_fact(MAX_ATOMIC_FACT_CHARS + 1))
    assert chars.value.reason == "too_many_characters"

    with pytest.raises(AtomicFactValidationError, match="32772 UTF-8 bytes") as utf8:
        validate_atomic_fact("🧠" * (MAX_ATOMIC_FACT_CHARS + 1))
    assert utf8.value.reason == "too_many_utf8_bytes"


def test_store_add_update_and_supersede_share_the_policy(tmp_path):
    store = MemoryStore(tmp_path / "policy.db", hrr_dim=32)
    exact = _ascii_fact(MAX_ATOMIC_FACT_CHARS)
    oversized = _ascii_fact(MAX_ATOMIC_FACT_CHARS + 1)
    try:
        fact_id = store.add_fact(exact)
        assert store.list_facts(limit=1, namespace="")[0]["content"] == exact

        with pytest.raises(AtomicFactValidationError):
            store.add_fact(oversized)
        with pytest.raises(AtomicFactValidationError):
            store.update_fact(fact_id, content=oversized)
        with pytest.raises(AtomicFactValidationError):
            store.supersede_fact(fact_id, oversized)

        row = store.read("SELECT content, status FROM facts WHERE fact_id = ?", (fact_id,))[0]
        assert row["content"] == exact
        assert row["status"] == "active"
    finally:
        store.close()


def test_capture_preserves_long_fact_and_rejects_oversized_candidate_explicitly():
    exact = "I prefer " + ("x" * (MAX_ATOMIC_FACT_CHARS - len("I prefer ")))
    candidates = capture.extract_candidates(exact)
    assert candidates[0].content == exact

    payload = [
        {
            "content": _ascii_fact(MAX_ATOMIC_FACT_CHARS + 1),
            "operation": "statement",
            "scope": "user",
        }
    ]
    with pytest.raises(AtomicFactValidationError) as exc:
        capture.candidates_from_json(payload)
    assert exc.value.reason == "too_many_characters"


def test_consolidation_and_batch_reject_oversized_content(tmp_path):
    store = MemoryStore(tmp_path / "pipeline.db", hrr_dim=32)
    retriever = FactRetriever(store, hrr_dim=32, hrr_weight=0.0)
    candidate = capture.FactCandidate(
        content=_ascii_fact(MAX_ATOMIC_FACT_CHARS + 1),
        operation="statement",
        scope="user",
    )
    try:
        with pytest.raises(AtomicFactValidationError):
            consolidation.classify_and_apply(store, retriever, candidate)

        result = ingest_candidates_batch(
            store,
            retriever,
            [candidate],
            namespace="policy-test",
            source=SourceContext(via="test"),
        )
        assert result.counts[STATUS_REJECTED] == 1
        assert "too_many_characters" in result.items[0].reason
        count = store.read(
            "SELECT COUNT(*) AS n FROM facts WHERE namespace = ?",
            ("policy-test",),
        )[0]["n"]
        assert count == 0
    finally:
        store.close()


def test_provider_tools_report_oversize_and_keep_secret_filtering(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "provider.db"), "hrr_dim": 32})
    provider.initialize(session_id="storage-policy", platform="cli")
    try:
        exact_response = provider.handle_tool_call(
            "fact_store",
            {"action": "add", "content": _spaced_fact(MAX_ATOMIC_FACT_CHARS)},
        )
        exact = json.loads(exact_response)
        oversized = provider.handle_tool_call(
            "fact_store",
            {"action": "add", "content": _ascii_fact(MAX_ATOMIC_FACT_CHARS + 1)},
        )
        oversized_update = provider.handle_tool_call(
            "fact_store",
            {
                "action": "update",
                "fact_id": exact["fact_id"],
                "content": _ascii_fact(MAX_ATOMIC_FACT_CHARS + 1),
            },
        )
        secret = provider.handle_tool_call(
            "fact_store",
            {"action": "add", "content": "My API key is sk-proj-abc123def456ghi789jkl012"},
        )

        assert exact["status"] == "added"
        assert "8193 characters" in oversized
        assert "8193 characters" in oversized_update
        assert "credential" in secret
        listed = json.loads(provider.handle_tool_call("fact_store", {"action": "list"}))
        assert listed["count"] == 1
        assert listed["facts"][0]["content"] == _spaced_fact(MAX_ATOMIC_FACT_CHARS)
    finally:
        provider.shutdown()


def test_capture_preview_reports_oversized_source_without_raising():
    result = preview_capture(_ascii_fact(MAX_ATOMIC_FACT_CHARS + 1))

    assert result["rule_candidates"] == []
    assert result["auxiliary"]["reason"] == "too_many_characters"
    assert result["writes_performed"] is False


def test_update_uses_one_normalized_value_for_sqlite_fts_entities_and_hrr(
    tmp_path,
    monkeypatch,
):
    store = MemoryStore(tmp_path / "consistent-update.db", hrr_dim=32)
    namespace = "consistency"
    original = 'Old Search Marker with "Old Entity"'
    fact_id = store.add_fact(original, namespace=namespace)
    normalized = (
        'Unicode finding café é and "New Entity".\n'
        "EVM 0x1234567890abcdef1234567890abcdef12345678\n"
        "Path /srv/hermes projects/config.yaml\n"
        "Command uv run pytest -q terminalmarker"
    )
    supplied = f" \n\t{normalized}\n  "
    entity_inputs: list[str] = []
    hrr_inputs: list[str] = []
    extract_entities = store._extract_entities
    compute_hrr_vector = store._compute_hrr_vector

    def record_entities(text: str) -> list[str]:
        entity_inputs.append(text)
        return extract_entities(text)

    def record_hrr(target_fact_id: int, text: str) -> None:
        hrr_inputs.append(text)
        compute_hrr_vector(target_fact_id, text)

    monkeypatch.setattr(store, "_extract_entities", record_entities)
    monkeypatch.setattr(store, "_compute_hrr_vector", record_hrr)
    try:
        assert store.update_fact(fact_id, content=supplied, namespace=namespace)

        row = store.read(
            "SELECT content FROM facts WHERE fact_id = ?",
            (fact_id,),
        )[0]
        assert row["content"] == normalized
        assert entity_inputs == [normalized]
        assert hrr_inputs == [normalized]
        assert store.search_facts("terminalmarker", min_trust=0.0, namespace=namespace)[0]["fact_id"] == fact_id
        assert store.search_facts("Old", min_trust=0.0, namespace=namespace) == []
        linked_entities = {
            row["name"]
            for row in store.read(
                "SELECT e.name FROM entities e JOIN fact_entities fe ON fe.entity_id = e.entity_id WHERE fe.fact_id = ?",
                (fact_id,),
            )
        }
        assert "New Entity" in linked_entities
        assert "Old Entity" not in linked_entities
    finally:
        store.close()


def test_add_and_supersede_use_normalized_content_for_all_derived_inputs(
    tmp_path,
    monkeypatch,
):
    store = MemoryStore(tmp_path / "consistent-add-supersede.db", hrr_dim=32)
    entity_inputs: list[str] = []
    hrr_inputs: list[str] = []
    extract_entities = store._extract_entities
    compute_hrr_vector = store._compute_hrr_vector

    def record_entities(text: str) -> list[str]:
        entity_inputs.append(text)
        return extract_entities(text)

    def record_hrr(fact_id: int, text: str) -> None:
        hrr_inputs.append(text)
        compute_hrr_vector(fact_id, text)

    monkeypatch.setattr(store, "_extract_entities", record_entities)
    monkeypatch.setattr(store, "_compute_hrr_vector", record_hrr)
    added_content = 'Added Unicode café with "Added Entity"\nand /srv/add.yaml'
    replacement = 'Replacement with "Replacement Entity" and 0x1234567890abcdef1234567890abcdef12345678\ncommand: uv run pytest -q'
    try:
        old_id = store.add_fact(f" \n{added_content}\n ", namespace="consistent")
        assert entity_inputs == [added_content]
        assert hrr_inputs == [added_content]

        entity_inputs.clear()
        hrr_inputs.clear()
        new_id = store.supersede_fact(
            old_id,
            f"\t{replacement}\n",
            namespace="consistent",
        )

        assert entity_inputs == [replacement]
        assert hrr_inputs == [replacement]
        rows = store.read(
            "SELECT fact_id, content, status, superseded_by FROM facts WHERE fact_id IN (?, ?) ORDER BY fact_id",
            (old_id, new_id),
        )
        assert [tuple(row) for row in rows] == [
            (old_id, added_content, "superseded", new_id),
            (new_id, replacement, "active", None),
        ]
        assert (
            store.search_facts(
                "Replacement",
                min_trust=0.0,
                namespace="consistent",
            )[0]["fact_id"]
            == new_id
        )
    finally:
        store.close()


def test_hybrid_candidate_over_200_characters_is_preserved_without_slicing():
    content = "User prefers " + ("technical value " * 30) + "final-marker"
    assert 200 < len(content) < MAX_ATOMIC_FACT_CHARS

    candidate = capture.candidates_from_json(
        [
            {
                "content": content,
                "operation": "statement",
                "scope": "user",
                "confidence": 0.9,
            }
        ]
    )[0]

    assert candidate.content == content
    assert candidate.content.endswith("final-marker")


def test_consolidation_and_batch_plan_with_the_normalized_persisted_value(tmp_path):
    class RecordingRetriever:
        def __init__(self) -> None:
            self.queries: list[str] = []

        def search(self, query, **_kwargs):
            self.queries.append(query)
            return []

    store = MemoryStore(tmp_path / "normalized-pipelines.db", hrr_dim=32)
    retriever = RecordingRetriever()
    normalized = "Multiline technical fact\nwith terminal-value"
    candidate = capture.FactCandidate(
        content=f"  {normalized}\n",
        operation="statement",
        scope="user",
    )
    try:
        single = consolidation.classify_and_apply(
            store,
            retriever,
            candidate,
            namespace="single",
        )
        batch = ingest_candidates_batch(
            store,
            retriever,
            [candidate],
            namespace="batch",
            source=SourceContext(via="test"),
        )

        assert single.action == "inserted"
        assert batch.counts["inserted"] == 1
        assert normalized in retriever.queries
        rows = store.read(
            "SELECT content, namespace FROM facts ORDER BY namespace",
        )
        assert [(row["content"], row["namespace"]) for row in rows] == [
            (normalized, "batch"),
            (normalized, "single"),
        ]
    finally:
        store.close()


def test_automatic_capture_and_legacy_extraction_use_consistent_store_paths(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "capture-paths.db"), "hrr_dim": 32})
    provider.initialize(session_id="consistent-capture", platform="cli")
    try:
        candidate = capture.FactCandidate(
            content="  User prefers café for exact Unicode paths.\n",
            operation="statement",
            scope="user",
        )
        assert (
            provider._apply_candidates(
                [candidate],
                extraction_method="rules",
                via="auto_capture",
            )
            == 1
        )
        provider._auto_extract_facts([{"role": "user", "content": "I prefer /srv/hermes/config.yaml."}])

        rows = provider._store.read("SELECT content, extraction_method FROM facts ORDER BY fact_id")
        assert [row["content"] for row in rows] == [
            "User prefers café for exact Unicode paths.",
            "Prefers /srv/hermes/config.yaml.",
        ]
        assert rows[0]["extraction_method"] == "rules"
    finally:
        provider.shutdown()


def test_oversized_and_unsafe_updates_leave_all_content_indexes_unchanged(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "rejected-writes.db"), "hrr_dim": 32})
    provider.initialize(session_id="rejected-writes", platform="cli")
    try:
        added = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "add", "content": 'Stable fact about "Stable Entity".'},
            )
        )
        before = _derived_snapshot(provider._store)

        oversized = provider.handle_tool_call(
            "fact_store",
            {
                "action": "update",
                "fact_id": added["fact_id"],
                "content": _ascii_fact(MAX_ATOMIC_FACT_CHARS + 1),
            },
        )
        unsafe = provider.handle_tool_call(
            "fact_store",
            {
                "action": "update",
                "fact_id": added["fact_id"],
                "content": _unsafe_boundary_fact(),
            },
        )

        assert "8193 characters" in oversized
        assert "credential" in unsafe
        assert _derived_snapshot(provider._store) == before
    finally:
        provider.shutdown()


def test_exact_boundary_firewall_scans_the_tail_before_add(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "boundary-firewall.db"), "hrr_dim": 32})
    provider.initialize(session_id="boundary-firewall", platform="cli")
    try:
        before = _derived_snapshot(provider._store)
        response = provider.handle_tool_call(
            "fact_store",
            {"action": "add", "content": _unsafe_boundary_fact()},
        )

        assert "credential" in response
        assert _derived_snapshot(provider._store) == before
    finally:
        provider.shutdown()


def test_non_numpy_update_keeps_fts_and_entities_consistent_without_vectors(
    tmp_path,
    numpy_disabled,
):
    store = MemoryStore(tmp_path / "non-numpy-consistency.db", hrr_dim=32)
    fact_id = store.add_fact('Initial marker with "Initial Entity"')
    normalized = 'Replacement marker with "Replacement Entity"\nand café'
    try:
        assert store.update_fact(fact_id, content=f"\n{normalized}\n")
        row = store.read(
            "SELECT content, hrr_vector FROM facts WHERE fact_id = ?",
            (fact_id,),
        )[0]
        assert row["content"] == normalized
        assert row["hrr_vector"] is None
        assert store.search_facts("Replacement", min_trust=0.0, namespace="")[0]["fact_id"] == fact_id
        assert store.search_facts("Initial", min_trust=0.0, namespace="") == []
        assert store.read("SELECT * FROM memory_banks") == []
    finally:
        store.close()


def test_numpy_update_vector_is_encoded_from_persisted_content(tmp_path, numpy_enabled):
    store = MemoryStore(tmp_path / "numpy-consistency.db", hrr_dim=32)
    fact_id = store.add_fact('Initial marker with "Initial Entity"')
    normalized = 'Unicode café with "Vector Entity"\nand terminal-vector-marker'
    try:
        assert store.update_fact(fact_id, content=f" \n{normalized}\n ")
        row = store.read(
            "SELECT content, hrr_vector FROM facts WHERE fact_id = ?",
            (fact_id,),
        )[0]
        entities = [
            entity["name"]
            for entity in store.read(
                "SELECT e.name FROM entities e JOIN fact_entities fe ON fe.entity_id = e.entity_id WHERE fe.fact_id = ? ORDER BY e.name",
                (fact_id,),
            )
        ]
        expected = hrr.phases_to_bytes(hrr.encode_fact(normalized, entities, 32))
        assert row["content"] == normalized
        assert row["hrr_vector"] == expected
        bank = store.read("SELECT fact_count FROM memory_banks")
        assert [item["fact_count"] for item in bank] == [1]
    finally:
        store.close()


def test_fact_store_get_returns_exact_full_content_and_is_read_only(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "get-full.db"), "hrr_dim": 32})
    provider.initialize(session_id="get-full", platform="cli")
    content = _full_content_fact()
    try:
        added = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {
                    "action": "add",
                    "content": content,
                    "category": "project",
                    "tags": "unicode,multiline,exact-value",
                },
            )
        )
        before = _database_snapshot(provider._store)

        result = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": added["fact_id"]},
            )
        )

        assert _database_snapshot(provider._store) == before
        assert result["fact"] == {
            "fact_id": added["fact_id"],
            "content": content,
            "content_length": MAX_ATOMIC_FACT_CHARS,
            "content_truncated": False,
            "category": "project",
            "tags": "unicode,multiline,exact-value",
            "entities": [{"name": "Boundary Entity", "type": "unknown"}],
            "trust_score": 0.5,
            "status": "active",
            "created_at": result["fact"]["created_at"],
            "updated_at": result["fact"]["updated_at"],
            "shared": False,
        }
        assert result["fact"]["created_at"]
        assert result["fact"]["updated_at"]
        assert "\n" in result["fact"]["content"]
        assert result["fact"]["content"].endswith(content[-100:])
    finally:
        provider.shutdown()


def test_fact_store_get_missing_cross_namespace_and_fail_closed_identity(tmp_path):
    db_path = tmp_path / "get-isolation.db"
    config = {"db_path": str(db_path), "hrr_dim": 32}
    owner = HolographicMemoryProvider(config=config)
    other = HolographicMemoryProvider(config=config)
    blocked = HolographicMemoryProvider(config=config)
    owner.initialize(session_id="owner", platform="telegram", chat_id="owner")
    other.initialize(session_id="other", platform="telegram", chat_id="other")
    blocked.initialize(session_id="blocked", platform="telegram")
    try:
        added = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "add", "content": "Owner-only exact fact"},
            )
        )

        missing = other.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": 999_999},
        )
        cross_namespace = other.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": added["fact_id"]},
        )
        no_identity = blocked.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": added["fact_id"]},
        )

        assert json.loads(missing) == {"error": "fact not found or unavailable"}
        assert json.loads(cross_namespace) == json.loads(missing)
        assert "Owner-only" not in cross_namespace
        assert "failing closed" in no_identity
        assert "Owner-only" not in no_identity
    finally:
        owner.shutdown()
        other.shutdown()
        blocked.shutdown()


def test_fact_store_get_shared_fact_requires_enablement_and_category_allowlist(tmp_path):
    db_path = tmp_path / "get-shared.db"
    enabled = {
        "db_path": str(db_path),
        "hrr_dim": 32,
        "shared_memory_enabled": "true",
        "shared_memory_categories": "public_docs",
    }
    owner = HolographicMemoryProvider(config=enabled)
    authorized = HolographicMemoryProvider(config=enabled)
    disabled = HolographicMemoryProvider(
        config={
            "db_path": str(db_path),
            "hrr_dim": 32,
        }
    )
    wrong_category = HolographicMemoryProvider(
        config={
            **enabled,
            "shared_memory_categories": "general",
        }
    )
    owner.initialize(session_id="owner", platform="telegram", chat_id="owner")
    try:
        added = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {
                    "action": "add",
                    "content": "Public runbook at /srv/docs/deploy.md",
                    "category": "public_docs",
                },
            )
        )
        shared = json.loads(
            owner.handle_tool_call(
                "fact_store",
                {"action": "share", "fact_id": added["fact_id"]},
            )
        )
        shared_id = shared["shared_fact_id"]

        authorized.initialize(session_id="authorized", platform="telegram", chat_id="authorized")
        disabled.initialize(session_id="disabled", platform="telegram", chat_id="disabled")
        wrong_category.initialize(
            session_id="wrong-category",
            platform="telegram",
            chat_id="wrong-category",
        )
        allowed = json.loads(
            authorized.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": shared_id},
            )
        )
        denied_disabled = disabled.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": shared_id},
        )
        denied_category = wrong_category.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": shared_id},
        )

        assert allowed["fact"]["content"] == "Public runbook at /srv/docs/deploy.md"
        assert allowed["fact"]["shared"] is True
        assert "Public runbook" not in denied_disabled
        assert "Public runbook" not in denied_category
        assert json.loads(denied_disabled) == {"error": "fact not found or unavailable"}
        assert json.loads(denied_category) == {"error": "fact not found or unavailable"}
    finally:
        owner.shutdown()
        authorized.shutdown()
        disabled.shutdown()
        wrong_category.shutdown()


def test_fact_store_get_hides_unsafe_superseded_and_forgotten_facts(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "get-hidden.db"), "hrr_dim": 32})
    provider.initialize(session_id="get-hidden", platform="cli")
    try:
        unsafe_id = provider._store.add_fact(
            "API key is sk-proj-abc123def456ghi789jkl012",
            namespace=provider._namespace,
        )
        old_id = provider._store.add_fact(
            "Old deployment path is /srv/legacy.yaml",
            namespace=provider._namespace,
        )
        new_id = provider._store.supersede_fact(
            old_id,
            "Current deployment path is /srv/current.yaml",
            namespace=provider._namespace,
        )
        forgotten_id = provider._store.add_fact(
            "Forget this multiline fact\nwith exact tail",
            namespace=provider._namespace,
        )
        assert provider._store.remove_fact(
            forgotten_id,
            namespace=provider._namespace,
            tombstone=True,
        )
        before = _database_snapshot(provider._store)

        unsafe = provider.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": unsafe_id},
        )
        superseded = provider.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": old_id},
        )
        forgotten = provider.handle_tool_call(
            "fact_store",
            {"action": "get", "fact_id": forgotten_id},
        )
        current = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": new_id},
            )
        )
        history = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "history"},
            )
        )

        assert "sk-proj" not in unsafe
        assert "legacy.yaml" not in superseded
        assert "exact tail" not in forgotten
        assert current["fact"]["content"].endswith("current.yaml")
        assert [fact["fact_id"] for fact in history["facts"]] == [old_id]
        assert _database_snapshot(provider._store) == before
    finally:
        provider.shutdown()


def test_fact_store_get_sanitizes_malformed_legacy_timestamps(tmp_path):
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "get-timestamps.db"), "hrr_dim": 32})
    provider.initialize(session_id="get-timestamps", platform="cli")
    try:
        fact_id = provider._store.add_fact(
            "Timestamp sanitization fact",
            namespace=provider._namespace,
        )
        provider._store._conn.execute(
            "UPDATE facts SET created_at = ?, updated_at = ? WHERE fact_id = ?",
            ("<script>bad</script>", "not-a-timestamp", fact_id),
        )
        provider._store._conn.commit()
        before = _database_snapshot(provider._store)

        result = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "get", "fact_id": fact_id},
            )
        )

        assert result["fact"]["created_at"] is None
        assert result["fact"]["updated_at"] is None
        assert _database_snapshot(provider._store) == before
    finally:
        provider.shutdown()
