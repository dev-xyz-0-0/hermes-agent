"""Lossless storage/serialization checks for Holographic fact content.

These tests deliberately write through ``MemoryStore`` rather than the capture
firewall.  Capture policy has its own, lower bounds; this module pins the
storage contract so those policy limits cannot be mistaken for a SQLite,
FTS5, HRR, tool-serialization, or viewer-serialization limitation.
"""

from __future__ import annotations

import json
import sqlite3

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic import viewer
from plugins.memory.holographic.diagnostics import _namespace_digest
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore


CONTRACT_ADDRESS = "0x1234567890abcdef1234567890abcdef12345678"
EXACT_PATH = "/srv/hermes projects/holographic/config.yaml"
EXACT_COMMAND = "uv run pytest -q tests/plugins/memory/test_holographic_storage_integrity.py"
EXACT_CONFIG = "recall_max_tokens: 700"
UNICODE_VALUE = "研究結果: café 🧠 🔐 é ≠ é"


def _long_fact() -> str:
    payload = {
        "contract": CONTRACT_ADDRESS,
        "path": EXACT_PATH,
        "command": EXACT_COMMAND,
        "config": EXACT_CONFIG,
        "unicode": UNICODE_VALUE,
        "finding": "The storage layer must preserve every code point and newline.",
    }
    header = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    research = "\n".join(f"finding-{index:04d}: exact technical observation {index:04d}" for index in range(90))
    content = f"roundtripsentinel\n{header}\n{research}\nfinal-marker: END-OF-FACT"
    assert len(content) > 4_000
    return content


def test_long_multiline_unicode_json_fact_survives_sqlite_reopen_and_fts(tmp_path):
    db_path = tmp_path / "memory_store.db"
    content = _long_fact()

    store = MemoryStore(db_path=db_path, hrr_dim=32)
    fact_id = store.add_fact(content, category="project", tags="roundtrip exact")
    store.close()

    reopened = MemoryStore(db_path=db_path, hrr_dim=32)
    try:
        row = reopened.read("SELECT content, length(content) AS chars FROM facts WHERE fact_id = ?", (fact_id,))[0]
        assert row["content"] == content
        assert row["chars"] == len(content)

        listed = reopened.list_facts(limit=10, namespace="")
        assert listed[0]["content"] == content

        results = FactRetriever(reopened, hrr_weight=0.0).search(
            "roundtripsentinel",
            min_trust=0.0,
            limit=10,
            namespace="",
        )
        assert results[0]["content"] == content
        assert results[0]["content"].endswith("final-marker: END-OF-FACT")
    finally:
        reopened.close()


def test_fact_store_list_and_search_json_preserve_full_stored_content(tmp_path):
    content = _long_fact()
    provider = HolographicMemoryProvider(config={"db_path": str(tmp_path / "memory_store.db"), "hrr_dim": 32, "hrr_weight": 0.0})
    provider.initialize(session_id="storage-integrity", platform="cli")
    try:
        fact_id = provider._store.add_fact(content, category="project", namespace=provider._namespace)

        listed = json.loads(provider.handle_tool_call("fact_store", {"action": "list", "limit": 10}))
        searched = json.loads(
            provider.handle_tool_call(
                "fact_store",
                {"action": "search", "query": "roundtripsentinel", "limit": 10},
            )
        )

        listed_fact = next(fact for fact in listed["facts"] if fact["fact_id"] == fact_id)
        searched_fact = next(fact for fact in searched["results"] if fact["fact_id"] == fact_id)
        assert listed_fact["content"] == content
        assert searched_fact["content"] == content
        assert CONTRACT_ADDRESS in searched_fact["content"]
        assert EXACT_PATH in searched_fact["content"]
        assert EXACT_COMMAND in searched_fact["content"]
        assert EXACT_CONFIG in searched_fact["content"]
        assert UNICODE_VALUE in searched_fact["content"]
    finally:
        provider.shutdown()


def test_viewer_detail_api_preserves_full_non_secret_content(tmp_path):
    db_path = tmp_path / "memory_store.db"
    namespace = "telegram:storage-integrity"
    content = _long_fact()
    store = MemoryStore(db_path=db_path, hrr_dim=32)
    fact_id = store.add_fact(content, category="project", namespace=namespace)
    store.close()

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        detail = viewer._api_fact_detail(conn, namespace, _namespace_digest(namespace), fact_id)
    finally:
        conn.close()

    assert detail is not None
    assert detail["fact"]["content"] == content
    assert detail["fact"]["content"].endswith("final-marker: END-OF-FACT")
