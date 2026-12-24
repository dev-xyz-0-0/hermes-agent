"""Tests for P2.1 — Token-based tool output budgets.

Covers:
- Per-category maximum inline tokens (shell, source_code, rpc, web, memory, default)
- Tool -> category mapping (known and unknown tools)
- apply_output_budget: externalization to artifact store, inline truncation fallback
- Exit codes, errors, structured fields, result counts preserved
- Truncation indicators and artifact references
- Config loading via load_budget_from_config
- Opt-in default (disabled = no enforcement)

No live provider calls. No artifact store writes to ~/.hermes.
"""

from unittest.mock import MagicMock

from agent.tool_output_budget import (
    DEFAULT_OUTPUT_BUDGETS,
    ToolOutputBudget,
    TruncationResult,
    apply_output_budget,
    load_budget_from_config,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _budget(enabled=True, **overrides):
    return ToolOutputBudget(enabled=enabled, **overrides)


# ---------------------------------------------------------------------------
# ToolOutputBudget: category mapping and max tokens
# ---------------------------------------------------------------------------


class TestToolOutputBudgetCategoryMapping:
    def test_default_budgets_match_proposed_values(self):
        assert DEFAULT_OUTPUT_BUDGETS["shell"] == 2_000
        assert DEFAULT_OUTPUT_BUDGETS["source_code"] == 4_000
        assert DEFAULT_OUTPUT_BUDGETS["rpc"] == 2_000
        assert DEFAULT_OUTPUT_BUDGETS["web"] == 3_000
        assert DEFAULT_OUTPUT_BUDGETS["memory"] == 1_500
        assert DEFAULT_OUTPUT_BUDGETS["default"] == 2_000

    def test_known_tool_category_mapping(self):
        b = _budget(enabled=True)
        assert b.category_for_tool("terminal") == "shell"
        assert b.category_for_tool("bash") == "shell"
        assert b.category_for_tool("execute_code") == "shell"
        assert b.category_for_tool("read_file") == "source_code"
        assert b.category_for_tool("write_file") == "source_code"
        assert b.category_for_tool("patch") == "source_code"
        assert b.category_for_tool("grep") == "source_code"
        assert b.category_for_tool("rpc_query") == "rpc"
        assert b.category_for_tool("eth_call") == "rpc"
        assert b.category_for_tool("web_search") == "web"
        assert b.category_for_tool("browser_navigate") == "web"
        assert b.category_for_tool("memory_search") == "memory"
        assert b.category_for_tool("holographic_query") == "memory"

    def test_unknown_tool_falls_back_to_default(self):
        b = _budget(enabled=True)
        assert b.category_for_tool("nonexistent_tool_xyz") == "default"

    def test_max_tokens_for_tool_returns_budget(self):
        b = _budget(enabled=True)
        assert b.max_tokens_for_tool("terminal") == 2_000
        assert b.max_tokens_for_tool("read_file") == 4_000
        assert b.max_tokens_for_tool("rpc_query") == 2_000
        assert b.max_tokens_for_tool("web_search") == 3_000
        assert b.max_tokens_for_tool("memory_search") == 1_500
        assert b.max_tokens_for_tool("unknown_tool") == 2_000

    def test_disabled_budget_returns_infinity(self):
        b = _budget(enabled=False)
        assert b.max_tokens_for_tool("terminal") == float("inf")
        assert b.exceeds_budget("terminal", "x" * 100000) is False
        assert b.within_budget("terminal", "x" * 100000) is True

    def test_exceeds_budget_uses_token_estimate(self):
        b = _budget(enabled=True)
        # 2001 chars => ~500 tokens est, under shell budget of 2000 tokens
        assert b.exceeds_budget("terminal", "x" * 2000) is False
        # 8001 chars => ~2000 tokens est, right at boundary (not >)
        assert b.exceeds_budget("terminal", "x" * 8000) is False
        # 8005 chars => ~2001 tokens est, exceeds shell budget
        assert b.exceeds_budget("terminal", "x" * 8005) is True

    def test_custom_config_budget_overrides_default(self):
        b = ToolOutputBudget(enabled=True, budgets={"shell": 500})
        assert b.max_tokens_for_tool("terminal") == 500
        assert b.exceeds_budget("terminal", "x" * 2100) is True  # ~525 tokens > 500

    def test_default_max_tokens_fallback(self):
        b = ToolOutputBudget(enabled=True, default_max_tokens=777, budgets={})
        assert b.max_tokens_for_tool("weird_tool") == 777


# ---------------------------------------------------------------------------
# apply_output_budget: within-budget passthrough
# ---------------------------------------------------------------------------


class TestApplyOutputBudgetWithinBudget:
    def test_content_within_budget_passthrough(self):
        b = _budget(enabled=True)
        content = "short result"
        res = apply_output_budget("terminal", content, b)
        assert isinstance(res, TruncationResult)
        assert res.content == content
        assert res.truncated is False
        assert res.original_tokens == res.retained_tokens
        assert res.artifact_id is None

    def test_disabled_budget_passthrough_even_for_huge_content(self):
        b = _budget(enabled=False)
        content = "x" * 100_000
        res = apply_output_budget("terminal", content, b)
        assert res.content == content
        assert res.truncated is False
        assert res.artifact_id is None


# ---------------------------------------------------------------------------
# apply_output_budget: artifact store externalization
# ---------------------------------------------------------------------------


class TestApplyOutputBudgetExternalization:
    def _make_store(self, enabled=True):
        store = MagicMock()
        store.enabled = enabled
        store.store.return_value = "art_abc123"
        return store

    def test_externalizes_when_over_budget_with_store_and_session(self):
        b = _budget(enabled=True)
        store = self._make_store()
        content = "x" * 50_000  # ~12500 tokens, over shell 2000
        res = apply_output_budget("terminal", content, b, artifact_store=store, session_id="s1", namespace="ns1")
        assert res.truncated is True
        assert res.artifact_id == "art_abc123"
        assert "artifact-ref" in res.content
        assert "art_abc123" in res.content
        assert "exceeds the inline budget" in res.content
        assert "Preview:" in res.content
        store.store.assert_called_once()
        call_kwargs = store.store.call_args.kwargs
        assert call_kwargs["session_id"] == "s1"
        assert call_kwargs["namespace"] == "ns1"
        assert call_kwargs["tool_name"] == "terminal"
        assert call_kwargs["content"] == content

    def test_externalization_preserves_error_structure_preview(self):
        b = _budget(enabled=True)
        store = self._make_store()
        # JSON error result with exit code — must appear in preview
        content = '{"success": false, "exit_code": 1, "error": "command not found", "output": "%s"}' % ("x" * 50_000)
        res = apply_output_budget("terminal", content, b, artifact_store=store, session_id="s1", namespace="ns1")
        assert res.truncated is True
        assert "exit_code" in res.content
        assert "command not found" in res.content

    def test_store_failure_falls_back_to_inline_truncation(self):
        b = _budget(enabled=True)
        store = self._make_store()
        store.store.side_effect = OSError("disk full")
        content = "x" * 50_000
        res = apply_output_budget("terminal", content, b, artifact_store=store, session_id="s1", namespace="ns1")
        assert res.truncated is True
        assert res.artifact_id is None
        assert "[Truncated:" in res.content
        assert res.content.endswith("Full output not available in context.]")

    def test_no_store_falls_back_to_inline_truncation(self):
        b = _budget(enabled=True)
        content = "x" * 50_000
        res = apply_output_budget("terminal", content, b, artifact_store=None, session_id=None)
        assert res.truncated is True
        assert res.artifact_id is None
        assert "[Truncated:" in res.content
        assert "inline budget is 2,000 tokens" in res.content

    def test_retained_tokens_reflect_returned_content(self):
        b = _budget(enabled=True)
        store = self._make_store()
        content = "x" * 50_000
        res = apply_output_budget("terminal", content, b, artifact_store=store, session_id="s1", namespace="ns1")
        assert res.retained_tokens > 0
        assert res.retained_tokens < res.original_tokens
        assert res.budget_tokens == 2_000


# ---------------------------------------------------------------------------
# load_budget_from_config
# ---------------------------------------------------------------------------


class TestLoadBudgetFromConfig:
    def test_empty_config_returns_disabled_budget(self):
        b = load_budget_from_config(None)
        assert b.enabled is False
        b = load_budget_from_config({})
        assert b.enabled is False

    def test_config_without_tool_output_section_returns_disabled(self):
        b = load_budget_from_config({"compression": {}})
        assert b.enabled is False

    def test_enabled_config_loads_budgets(self):
        cfg = {
            "compression": {
                "tool_output": {
                    "enabled": True,
                    "default_max_tokens": 777,
                    "budgets": {"shell": 500, "web": 900},
                    "tool_categories": {"my_tool": "rpc"},
                }
            }
        }
        b = load_budget_from_config(cfg)
        assert b.enabled is True
        assert b.default_max_tokens == 777
        assert b.budgets["shell"] == 500
        assert b.budgets["web"] == 900
        # default still present for categories not overridden
        assert b.budgets["default"] == DEFAULT_OUTPUT_BUDGETS["default"]
        assert b.category_for_tool("my_tool") == "rpc"
        assert b.max_tokens_for_tool("my_tool") == 2_000  # rpc default

    def test_invalid_budget_values_are_ignored_with_warning(self):
        cfg = {
            "compression": {
                "tool_output": {
                    "enabled": True,
                    "budgets": {"shell": "not-a-number"},
                }
            }
        }
        b = load_budget_from_config(cfg)
        assert b.budgets["shell"] == DEFAULT_OUTPUT_BUDGETS["shell"]
