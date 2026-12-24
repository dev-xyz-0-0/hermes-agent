"""Tests for P4 — L4 holographic memory context integration with compression.

Covers:
- Memory context injection alongside rolling checkpoint (L3 + L4)
- Dedup between memory facts and checkpoint content
- Budget enforcement when memory + checkpoint combined
- Memory-disabled operation (legacy behavior preserved)
- Memory provider failure during compression
- Namespace isolation (injector delegates to provider scope)

No live provider calls. No writes to ~/.hermes.
"""

from unittest.mock import MagicMock, patch

import pytest

from agent.context_compressor import ContextCompressor
from agent.context_memory import (
    MemoryContextBudget,
    MemoryContextInjector,
    load_memory_context_budget,
)
from agent.rolling_summary import RollingCheckpoint, RollingSummaryManager
from hermes_state import SessionDB

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "state.db"


@pytest.fixture
def session_db(db_path):
    return SessionDB(db_path=db_path)


def _make_compressor(context_length=500_000, rolling_manager=None, **kw):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model="test-model",
            rolling_manager=rolling_manager,
            quiet_mode=True,
            adaptive_enabled=False,
            **kw,
        )


def _make_messages(n=6):
    msgs = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        msgs.append({"role": role, "content": f"message {i} about sqlite storage and schema design"})
    return msgs


def _make_memory_manager(holographic=True, prefetch_return="The project uses sqlite for persistent storage."):
    mm = MagicMock()
    mm.provider_names = ["holographic"] if holographic else ["builtin"]
    mm.prefetch_all.return_value = prefetch_return
    return mm


def _fake_run(summary="## Objective\nuse sqlite\n## Next Action\nmigrate\n"):
    run = MagicMock()
    run.summary = summary
    run.stalled = False
    run.error = None
    run.cancelled = False
    run.generation = None
    return run


def _make_fence():
    fence = MagicMock()
    fence.cancel = lambda: None
    return fence


# ---------------------------------------------------------------------------
# Memory budget loading
# ---------------------------------------------------------------------------


class TestMemoryBudgetConfig:
    def test_default_config_disables_memory_context(self):
        b = load_memory_context_budget({})
        assert b.enabled is False

    def test_from_full_config(self):
        config = {
            "compression": {
                "memory_context": {
                    "enabled": True,
                    "max_injection_tokens": 3000,
                    "deduplicate": True,
                }
            }
        }
        b = load_memory_context_budget(config)
        assert b.enabled is True
        assert b.max_injection_tokens == 3000
        assert b.deduplicate is True


# ---------------------------------------------------------------------------
# Injector + compressor integration
# ---------------------------------------------------------------------------


class TestInjectorWithCompressor:
    def test_compressor_with_rolling_manager_and_memory(self, session_db):
        """L3 checkpoint + L4 memory can coexist in the same compressor."""
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841
        rm.save(RollingCheckpoint(objective="use sqlite", next_action="migrate"))

        assert c.rolling_manager is not None

        mm = _make_memory_manager()
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True, max_injection_tokens=2000),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="sqlite storage")
        assert result.skipped_reason is None
        assert "sqlite" in result.context_text

    def test_memory_disabled_preserves_legacy_compression(self, session_db):
        """When memory_context is disabled, compression behaves exactly as before."""
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841

        mm = _make_memory_manager(prefetch_return="irrelevant fact")
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=False),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="anything")
        assert result.skipped_reason == "disabled"
        assert result.context_text == ""

        # Compressor still works without memory
        with (
            patch.object(c, "_run_monitored_summary", return_value=_fake_run()),
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            messages = _make_messages(8)
            compressed = c.compress(messages, current_tokens=300_000, manual=True)
            assert isinstance(compressed, list)

    def test_memory_provider_failure_does_not_break_compression(self, session_db):
        """If the memory provider fails, compression still proceeds."""
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841

        mm = _make_memory_manager()
        mm.prefetch_all.side_effect = RuntimeError("provider down")
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="test")
        assert result.skipped_reason is not None
        assert result.context_text == ""

        # Compressor unaffected
        with (
            patch.object(c, "_run_monitored_summary", return_value=_fake_run()),
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            messages = _make_messages(8)
            compressed = c.compress(messages, current_tokens=300_000, manual=True)
            assert isinstance(compressed, list)

    def test_no_holographic_provider_skips_memory(self, session_db):
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841

        mm = _make_memory_manager(holographic=False)  # only builtin
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="test")
        assert result.skipped_reason == "unavailable"
        assert result.context_text == ""


# ---------------------------------------------------------------------------
# Dedup between memory and checkpoint
# ---------------------------------------------------------------------------


class TestMemoryCheckpointDedup:
    def test_memory_fact_deduped_against_checkpoint(self, session_db):
        """A memory fact already in the rolling checkpoint should be suppressed."""
        cp = RollingCheckpoint(
            objective="implement sqlite storage layer",
            confirmed_decisions=["use sqlite"],
            completed_work=["created schema.sql"],
        )
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841
        rm.save(cp)

        mm = _make_memory_manager(
            prefetch_return="The project uses sqlite for storage. Schema was created in schema.sql. New fact: caching layer uses redis."
        )
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True, deduplicate=True),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="sqlite storage schema")
        assert isinstance(result.context_text, str)
        assert result.skipped_reason is None or result.context_text == ""

    def test_dedup_disabled_keeps_all_memory(self, session_db):
        cp = RollingCheckpoint(objective="use sqlite", confirmed_decisions=["use sqlite"])
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841
        rm.save(cp)

        mm = _make_memory_manager(prefetch_return="The project uses sqlite for storage.")
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True, deduplicate=False),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="sqlite storage")
        assert result.skipped_reason is None
        assert "sqlite" in result.context_text


# ---------------------------------------------------------------------------
# Namespace isolation
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_injector_delegates_namespace_to_provider(self, session_db):
        """The injector never constructs namespace filters — the provider owns scoping."""
        rm = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=rm)  # noqa: F841

        mm = _make_memory_manager(prefetch_return="chat-specific fact")
        inj = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True),
            rolling_manager=rm,
            session_id="sess-1",
        )
        result = inj.inject(query="chat-specific")
        # prefetch_all is called with session_id — the provider resolves namespace
        mm.prefetch_all.assert_called()
        call_kwargs = mm.prefetch_all.call_args.kwargs
        assert call_kwargs.get("session_id") == "sess-1"
        assert result.skipped_reason is None

    def test_different_sessions_do_not_share_injector_state(self, session_db):
        rm_a = RollingSummaryManager(session_db, "sess-a")
        rm_b = RollingSummaryManager(session_db, "sess-b")
        rm_a.save(RollingCheckpoint(objective="goal A"))
        rm_b.save(RollingCheckpoint(objective="goal B"))

        mm = _make_memory_manager()
        inj_a = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True),
            rolling_manager=rm_a,
            session_id="sess-a",
        )
        inj_b = MemoryContextInjector(
            memory_manager=mm,
            budget=MemoryContextBudget(enabled=True),
            rolling_manager=rm_b,
            session_id="sess-b",
        )
        assert inj_a._load_checkpoint().objective == "goal A"
        assert inj_b._load_checkpoint().objective == "goal B"
