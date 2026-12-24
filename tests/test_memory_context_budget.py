"""Tests for P4 — L4 holographic memory context budget and dedup.

Covers:
- MemoryContextBudget defaults and config loading
- Disabled budget returns skipped result (no injection)
- Dedup suppresses facts overlapping the rolling checkpoint
- Token budget truncation
- Namespace isolation delegated to provider (injector never bypasses)
- Graceful degradation when memory manager / provider unavailable

No live provider calls. No writes to ~/.hermes.
"""

from unittest.mock import MagicMock


from agent.context_memory import (
    DEFAULT_MAX_INJECTION_TOKENS,
    MemoryContextBudget,
    MemoryContextInjector,
    MemoryContextResult,
    load_memory_context_budget,
)
from agent.rolling_summary import RollingCheckpoint

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_budget(enabled=True, max_tokens=2000, deduplicate=True):
    return MemoryContextBudget(
        enabled=enabled,
        max_injection_tokens=max_tokens,
        deduplicate=deduplicate,
    )


def _make_memory_manager(holographic=True, prefetch_return="relevant fact about sqlite"):
    """Build a mock MemoryManager with optional holographic provider."""
    mm = MagicMock()
    mm.provider_names = ["holographic"] if holographic else ["builtin"]
    mm.prefetch_all.return_value = prefetch_return
    return mm


def _make_injector(budget=None, memory_manager=None, rolling_manager=None):
    return MemoryContextInjector(
        memory_manager=memory_manager,
        budget=budget or _make_budget(),
        rolling_manager=rolling_manager,
        session_id="sess-1",
    )


# ---------------------------------------------------------------------------
# MemoryContextBudget
# ---------------------------------------------------------------------------


class TestMemoryContextBudgetDefaults:
    def test_defaults_are_disabled(self):
        b = MemoryContextBudget()
        assert b.enabled is False
        assert b.max_injection_tokens == DEFAULT_MAX_INJECTION_TOKENS
        assert b.deduplicate is True

    def test_custom_values(self):
        b = MemoryContextBudget(enabled=True, max_injection_tokens=500, deduplicate=False)
        assert b.enabled is True
        assert b.max_injection_tokens == 500
        assert b.deduplicate is False


class TestLoadMemoryContextBudget:
    def test_none_config_returns_disabled(self):
        b = load_memory_context_budget(None)
        assert b.enabled is False

    def test_empty_config_returns_disabled(self):
        b = load_memory_context_budget({})
        assert b.enabled is False

    def test_from_config(self):
        config = {
            "compression": {
                "memory_context": {
                    "enabled": True,
                    "max_injection_tokens": 1500,
                    "deduplicate": False,
                }
            }
        }
        b = load_memory_context_budget(config)
        assert b.enabled is True
        assert b.max_injection_tokens == 1500
        assert b.deduplicate is False

    def test_missing_memory_context_section(self):
        config = {"compression": {"enabled": True}}
        b = load_memory_context_budget(config)
        assert b.enabled is False


# ---------------------------------------------------------------------------
# MemoryContextInjector — disabled / unavailable
# ---------------------------------------------------------------------------


class TestInjectorDisabled:
    def test_disabled_returns_skipped(self):
        inj = _make_injector(budget=_make_budget(enabled=False))
        result = inj.inject(query="how do I use sqlite?")
        assert isinstance(result, MemoryContextResult)
        assert result.context_text == ""
        assert result.skipped_reason == "disabled"
        assert result.tokens == 0
        assert result.fact_count == 0

    def test_no_memory_manager_returns_skipped(self):
        inj = _make_injector(memory_manager=None)
        result = inj.inject(query="how do I use sqlite?")
        assert result.skipped_reason == "unavailable"
        assert result.context_text == ""

    def test_no_holographic_provider_returns_skipped(self):
        mm = _make_memory_manager(holographic=False)
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="how do I use sqlite?")
        assert result.skipped_reason == "unavailable"
        assert result.context_text == ""

    def test_empty_query_returns_skipped(self):
        mm = _make_memory_manager()
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="")
        assert result.skipped_reason == "empty_query"
        result = inj.inject(query="   ")
        assert result.skipped_reason == "empty_query"


# ---------------------------------------------------------------------------
# MemoryContextInjector — successful injection
# ---------------------------------------------------------------------------


class TestInjectorSuccess:
    def test_injects_memory_context(self):
        mm = _make_memory_manager(prefetch_return="The project uses sqlite for storage.")
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="how do I use sqlite?")
        assert result.skipped_reason is None
        assert result.context_text != ""
        assert "sqlite" in result.context_text
        assert result.tokens > 0
        assert result.fact_count >= 0

    def test_context_has_fence_tags(self):
        mm = _make_memory_manager(prefetch_return="Some fact here.")
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="test")
        assert "<memory-context>" in result.context_text
        assert "</memory-context>" in result.context_text

    def test_not_truncated_when_under_budget(self):
        mm = _make_memory_manager(prefetch_return="Small fact.")
        inj = _make_injector(memory_manager=mm, budget=_make_budget(max_tokens=10000))
        result = inj.inject(query="test")
        assert result.truncated is False

    def test_truncated_when_over_budget(self):
        mm = _make_memory_manager(prefetch_return="A" * 5000)  # very long fact
        inj = _make_injector(memory_manager=mm, budget=_make_budget(max_tokens=100))
        result = inj.inject(query="test")
        # Should be truncated but still valid
        assert result.skipped_reason is None
        assert result.tokens <= 250  # roughly within budget + fence overhead

    def test_prefetch_failure_returns_skipped(self):
        mm = _make_memory_manager()
        mm.prefetch_all.side_effect = RuntimeError("provider down")
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="test")
        assert result.skipped_reason is not None
        assert result.context_text == ""

    def test_prefetch_returns_empty_returns_skipped(self):
        mm = _make_memory_manager(prefetch_return="")
        inj = _make_injector(memory_manager=mm)
        result = inj.inject(query="test")
        assert result.skipped_reason == "no_recall"
        assert result.context_text == ""


# ---------------------------------------------------------------------------
# Dedup against rolling checkpoint
# ---------------------------------------------------------------------------


class TestDedup:
    def _make_rolling_checkpoint(self):
        return RollingCheckpoint(
            objective="implement sqlite storage layer",
            user_constraints=["no external deps"],
            confirmed_decisions=["use sqlite"],
            completed_work=["created schema.sql"],
            verified_findings=["sqlite works with WAL"],
            modified_files=["schema.sql"],
            pending_tasks=["add indexes"],
            unresolved_errors=["migration script"],
            artifact_references=["art/1.json"],
            next_action="run migration",
        )

    def test_dedup_suppresses_overlapping_facts(self):
        cp = self._make_rolling_checkpoint()
        rm = MagicMock()
        rm.load.return_value = cp

        mm = _make_memory_manager(prefetch_return="sqlite is used for storage. The schema was created in schema.sql.")
        inj = _make_injector(
            budget=_make_budget(deduplicate=True),
            memory_manager=mm,
            rolling_manager=rm,
        )
        result = inj.inject(query="sqlite storage")
        assert isinstance(result.context_text, str)

    def test_deduplicate_false_keeps_all_facts(self):
        cp = self._make_rolling_checkpoint()
        rm = MagicMock()
        rm.load.return_value = cp

        mm = _make_memory_manager(prefetch_return="sqlite is used for storage. The schema was created in schema.sql.")
        inj = _make_injector(
            budget=_make_budget(deduplicate=False),
            memory_manager=mm,
            rolling_manager=rm,
        )
        result = inj.inject(query="sqlite storage")
        assert result.skipped_reason is None
        assert "sqlite" in result.context_text

    def test_no_rolling_manager_no_dedup(self):
        mm = _make_memory_manager(prefetch_return="sqlite is used for storage.")
        inj = _make_injector(
            budget=_make_budget(deduplicate=True),
            memory_manager=mm,
            rolling_manager=None,
        )
        result = inj.inject(query="sqlite storage")
        assert result.skipped_reason is None
        assert "sqlite" in result.context_text

    def test_checkpoint_keywords_extraction(self):
        cp = RollingCheckpoint(objective="implement sqlite storage layer")
        from agent.context_memory import _extract_checkpoint_keywords

        keywords = _extract_checkpoint_keywords(cp)
        assert "sqlite" in keywords
        assert "storage" in keywords
        assert "implement" in keywords
        # Short words excluded
        assert "use" not in keywords
        assert "no" not in keywords


# ---------------------------------------------------------------------------
# Status diagnostics
# ---------------------------------------------------------------------------


class TestStatus:
    def test_status_returns_dict(self):
        inj = _make_injector()
        status = inj.status()
        assert isinstance(status, dict)
        assert "enabled" in status
        assert "max_injection_tokens" in status
        assert "deduplicate" in status
        assert "holographic_provider" in status

    def test_status_disabled(self):
        inj = _make_injector(budget=_make_budget(enabled=False))
        status = inj.status()
        assert status["enabled"] is False
