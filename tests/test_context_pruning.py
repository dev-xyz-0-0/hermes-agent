"""Tests for P2.3 — Token-budget-aware tool-result pruning.

Covers:
- Aggregate token ceiling across retained tool results
- Preservation of most recent results within protect_tail_tokens
- Preservation of unresolved tool operations (call without result)
- Tool-call/result pairing (content replaced, id/message retained)
- Count-based pruning regression (_prune_old_tool_results)
- No double pruning / idempotent on already-pruned placeholders

No live provider calls.
"""

from unittest.mock import patch

from agent.context_compressor import (
    _PRUNED_TOOL_PLACEHOLDER,
    ContextCompressor,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tool_result_msg(tool_call_id, content, role="tool"):
    return {"role": role, "content": content, "tool_call_id": tool_call_id}


def _assistant_with_tool_call(tool_call_id, name="terminal"):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": tool_call_id, "function": {"name": name, "arguments": "{}"}}],
    }


def _make_compressor(context_length=500_000, threshold_percent=0.50, protect_last_n=20):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model="test-model",
            threshold_percent=threshold_percent,
            protect_last_n=protect_last_n,
            quiet_mode=True,
        )


# ---------------------------------------------------------------------------
# _prune_tool_results_by_token_budget
# ---------------------------------------------------------------------------


class TestTokenBudgetPruning:
    def test_prunes_over_budget_keeps_recent_within_tail(self):
        c = _make_compressor()
        # 3 tool results, each ~500 tokens (2000 chars). Budget 1000 tokens,
        # protect_tail_tokens 600 (keeps one recent result).
        msgs = [
            _tool_result_msg("tc1", "x" * 2000),  # ~500 tokens, oldest
            _tool_result_msg("tc2", "x" * 2000),  # ~500 tokens
            _tool_result_msg("tc3", "x" * 2000),  # ~500 tokens, most recent
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(msgs, max_tool_result_tokens=1000, protect_tail_tokens=600)
        # Most recent (tc3) kept by tail; one of tc1/tc2 kept by budget; other pruned.
        kept = [m for m in pruned if m.get("role") == "tool" and m["content"] != _PRUNED_TOOL_PLACEHOLDER]
        assert len(kept) >= 1
        assert pruned[-1]["content"] != _PRUNED_TOOL_PLACEHOLDER  # most recent kept
        assert count >= 1
        assert reclaimed > 0

    def test_preserves_unresolved_tool_operation(self):
        c = _make_compressor()
        # tc3 is unresolved (no assistant call for it yet) — must be kept even
        # though it's over budget.
        msgs = [
            _tool_result_msg("tc1", "x" * 2000),  # ~500 tokens
            _tool_result_msg("tc2", "x" * 2000),  # ~500 tokens
            _tool_result_msg("tc3", "x" * 2000),  # unresolved, ~500 tokens
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(
            msgs, max_tool_result_tokens=600, protect_tail_tokens=0, unresolved_tool_call_ids={"tc3"}
        )
        # tc3 must be kept (unresolved). tc1/tc2 pruned to fit budget.
        tool_msgs = [m for m in pruned if m.get("role") == "tool"]
        kept_ids = {m["tool_call_id"] for m in tool_msgs if m["content"] != _PRUNED_TOOL_PLACEHOLDER}
        assert "tc3" in kept_ids
        assert count >= 1  # at least one of tc1/tc2 pruned

    def test_preserves_tool_call_result_pairing(self):
        c = _make_compressor()
        msgs = [
            _assistant_with_tool_call("tc1"),
            _tool_result_msg("tc1", "x" * 5000),  # over budget, will be pruned
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(msgs, max_tool_result_tokens=100, protect_tail_tokens=0)
        # The tool message remains with its tool_call_id; only content replaced.
        tool_msg = pruned[1]
        assert tool_msg["role"] == "tool"
        assert tool_msg["tool_call_id"] == "tc1"
        assert tool_msg["content"] == _PRUNED_TOOL_PLACEHOLDER
        # The assistant message with the tool call is untouched.
        assert pruned[0]["role"] == "assistant"
        assert pruned[0]["tool_calls"][0]["id"] == "tc1"

    def test_idempotent_on_already_pruned(self):
        c = _make_compressor()
        msgs = [
            _tool_result_msg("tc1", _PRUNED_TOOL_PLACEHOLDER),
            _tool_result_msg("tc2", "x" * 2000),
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(msgs, max_tool_result_tokens=100, protect_tail_tokens=0)
        # Already-pruned placeholder not re-pruned; tc2 pruned.
        assert pruned[0]["content"] == _PRUNED_TOOL_PLACEHOLDER
        assert pruned[1]["content"] == _PRUNED_TOOL_PLACEHOLDER
        assert count == 1
        assert reclaimed > 0

    def test_empty_messages(self):
        c = _make_compressor()
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget([], max_tool_result_tokens=1000)
        assert pruned == []
        assert reclaimed == 0
        assert count == 0

    def test_no_tool_results_nothing_pruned(self):
        c = _make_compressor()
        msgs = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(msgs, max_tool_result_tokens=1000)
        assert reclaimed == 0
        assert count == 0
        assert pruned[0]["content"] == "hello"

    def test_budget_large_enough_keeps_all(self):
        c = _make_compressor()
        msgs = [
            _tool_result_msg("tc1", "x" * 2000),
            _tool_result_msg("tc2", "x" * 2000),
        ]
        pruned, reclaimed, count = c._prune_tool_results_by_token_budget(msgs, max_tool_result_tokens=10_000, protect_tail_tokens=0)
        assert count == 0
        assert reclaimed == 0
        for m in pruned:
            assert m["content"] != _PRUNED_TOOL_PLACEHOLDER


# ---------------------------------------------------------------------------
# Count-based pruning regression (_prune_old_tool_results)
# ---------------------------------------------------------------------------


class TestCountBasedPruningRegression:
    def test_protects_tail_count_messages(self):
        c = _make_compressor()
        # 6 tool results; protect_tail_count = protect_last_n * 3 = 60, so none
        # pruned when there are few messages.
        msgs = [_tool_result_msg(f"tc{i}", f"content {i}" * 50) for i in range(5)]
        pruned, count = c._prune_old_tool_results(msgs, protect_tail_count=60)
        assert count == 0
        assert all(m["content"] != _PRUNED_TOOL_PLACEHOLDER for m in pruned)

    def test_prunes_old_tool_results_beyond_tail(self):
        c = _make_compressor()
        msgs = [_tool_result_msg(f"tc{i}", "x" * 500) for i in range(10)]
        pruned, count = c._prune_old_tool_results(msgs, protect_tail_count=3)
        # Last 3 protected; first 7 pruned (content > 200 chars).
        assert count == 7
        kept = [m for m in pruned[-3:] if m.get("role") == "tool"]
        assert len(kept) == 3
        for m in kept:
            assert m["content"] != _PRUNED_TOOL_PLACEHOLDER

    def test_does_not_prune_short_content(self):
        c = _make_compressor()
        msgs = [_tool_result_msg(f"tc{i}", "ok") for i in range(10)]
        pruned, count = c._prune_old_tool_results(msgs, protect_tail_count=0)
        assert count == 0  # content <= 200 chars is not pruned
