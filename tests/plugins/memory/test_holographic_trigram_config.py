"""Tests for the `use_trigram` config wiring in HolographicMemoryProvider.

Covers config.yaml values (true / false / omitted / invalid), pass-through to
FactRetriever, diagnostics exposure, and namespace isolation when trigram is ON.

All tests use tmp_path databases — never ~/.hermes/.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic import HolographicMemoryProvider


def _make_provider(tmp_path, *, platform: str, chat_id: str = "", **config):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "memory_store.db"),
            "hrr_dim": 32,
            "prefetch_min_coverage": 0.1,
            **config,
        }
    )
    kwargs = {
        "session_id": f"sess-{platform}-{chat_id or 'cli'}",
        "platform": platform,
        "hermes_home": str(tmp_path),
    }
    if chat_id:
        kwargs["chat_id"] = chat_id
    provider.initialize(**kwargs)
    return provider


class TestUseTrigramConfigValues:
    """Config.yaml value coercion for `use_trigram`."""

    def test_use_trigram_true(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="true")
        try:
            assert provider._use_trigram is True
            assert provider._retriever.use_trigram is True
        finally:
            provider.shutdown()

    def test_use_trigram_false(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="false")
        try:
            assert provider._use_trigram is False
            assert provider._retriever.use_trigram is False
        finally:
            provider.shutdown()

    def test_use_trigram_omitted_defaults_false(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli")
        try:
            assert provider._use_trigram is False
            assert provider._retriever.use_trigram is False
        finally:
            provider.shutdown()

    def test_use_trigram_invalid_defaults_false(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="maybe")
        try:
            assert provider._use_trigram is False
            assert provider._retriever.use_trigram is False
        finally:
            provider.shutdown()

    def test_use_trigram_bool_true_passthrough(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram=True)
        try:
            assert provider._use_trigram is True
            assert provider._retriever.use_trigram is True
        finally:
            provider.shutdown()

    def test_use_trigram_bool_false_passthrough(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram=False)
        try:
            assert provider._use_trigram is False
            assert provider._retriever.use_trigram is False
        finally:
            provider.shutdown()


class TestUseTrigramDiagnostics:
    """`use_trigram` appears in provider diagnostics matching the config value."""

    def test_diagnostics_reflects_use_trigram_true(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="true")
        try:
            diag = provider._diagnostics()
            assert diag["use_trigram"] is True
        finally:
            provider.shutdown()

    def test_diagnostics_reflects_use_trigram_false(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="false")
        try:
            diag = provider._diagnostics()
            assert diag["use_trigram"] is False
        finally:
            provider.shutdown()

    def test_diagnostics_reflects_use_trigram_omitted(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli")
        try:
            diag = provider._diagnostics()
            assert diag["use_trigram"] is False
        finally:
            provider.shutdown()

    def test_diagnostics_via_fact_store_tool(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli", use_trigram="true")
        try:
            result = provider._handle_fact_store({"action": "diagnostics"})
            parsed = json.loads(result)
            assert parsed["use_trigram"] is True
        finally:
            provider.shutdown()


class TestUseTrigramNamespaceIsolation:
    """Cross-namespace queries must not leak results when trigram is ON."""

    def test_trigram_on_no_cross_namespace_leak(self, tmp_path):
        chat_a = _make_provider(tmp_path, platform="telegram", chat_id="chat_A", use_trigram="true")
        chat_b = _make_provider(tmp_path, platform="telegram", chat_id="chat_B", use_trigram="true")
        try:
            # Insert a fact with a partial-identifier-like token into chat_A only.
            chat_a._store.add_fact(
                "Contract owner is 0x742d35Cc6634C0532925a3b844Bc454e4438f44e",
                category="blockchain",
                namespace="telegram:chat_A",
            )
            chat_b._store.add_fact(
                "Unrelated note about 0xdeadbeef",
                category="blockchain",
                namespace="telegram:chat_B",
            )

            # Search chat_B's namespace for the partial address from chat_A.
            # Trigram ON should still respect namespace= chat_B.
            results_b = chat_b._retriever.search(
                "0x742d35",
                category="blockchain",
                min_trust=0.0,
                limit=5,
                namespace="telegram:chat_B",
            )
            fact_ids_b = {r["fact_id"] for r in results_b}
            # chat_A's fact must not appear in chat_B's results.
            a_fact_id = chat_a._store._conn.execute(
                "SELECT fact_id FROM facts WHERE content LIKE ?",
                ("%0x742d35%",),
            ).fetchone()[0]
            assert a_fact_id not in fact_ids_b

            # Search chat_A's namespace — the fact should be findable.
            results_a = chat_a._retriever.search(
                "0x742d35",
                category="blockchain",
                min_trust=0.0,
                limit=5,
                namespace="telegram:chat_A",
            )
            assert a_fact_id in {r["fact_id"] for r in results_a}
        finally:
            chat_a.shutdown()
            chat_b.shutdown()

    def test_trigram_off_retrieval_unchanged(self, tmp_path):
        chat_a = _make_provider(tmp_path, platform="telegram", chat_id="chat_A", use_trigram="false")
        chat_b = _make_provider(tmp_path, platform="telegram", chat_id="chat_B", use_trigram="false")
        try:
            chat_a._store.add_fact(
                "Contract owner is 0x742d35Cc6634C0532925a3b844Bc454e4438f44e",
                category="blockchain",
                namespace="telegram:chat_A",
            )
            chat_b._store.add_fact(
                "Unrelated note about 0xdeadbeef",
                category="blockchain",
                namespace="telegram:chat_B",
            )

            results_b = chat_b._retriever.search(
                "0x742d35",
                category="blockchain",
                min_trust=0.0,
                limit=5,
                namespace="telegram:chat_B",
            )
            assert len(results_b) == 0

            results_a = chat_a._retriever.search(
                "0x742d35",
                category="blockchain",
                min_trust=0.0,
                limit=5,
                namespace="telegram:chat_A",
            )
            # Without trigram, partial-address search won't match via FTS5
            # (standard tokenizer splits on non-alphanumeric), so this may
            # return empty — the key assertion is no cross-namespace leak.
            assert all(r["namespace"] == "telegram:chat_A" for r in results_a)
        finally:
            chat_a.shutdown()
            chat_b.shutdown()


class TestUseTrigramConfigSchema:
    """The config schema exposes `use_trigram` with correct metadata."""

    def test_config_schema_includes_use_trigram(self, tmp_path):
        provider = _make_provider(tmp_path, platform="cli")
        try:
            schema = provider.get_config_schema()
            keys = {entry["key"] for entry in schema}
            assert "use_trigram" in keys
            entry = next(e for e in schema if e["key"] == "use_trigram")
            assert entry["default"] == "false"
            assert entry["choices"] == ["true", "false"]
            assert "trigram" in entry["description"].lower()
        finally:
            provider.shutdown()
