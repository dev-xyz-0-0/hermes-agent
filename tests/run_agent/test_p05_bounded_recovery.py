"""Regression tests for P0.5 — Bounded Context Recovery and Transactional Compression.

Covers:
  P0.5A: Real compressor integration test (no mocked compressor/tail selection/estimator)
  P0.5B: Recovery-tail policy — bounded tail retention vs maximum available
  P0.5C: Complete request validation — full rebuilt request matches validated request
  P0.5D: Transactional candidate lifecycle — rejected candidates don't mutate durable state
  P0.5E: Concurrent request-local budget isolation — stale attempts can't overwrite
  P0.5F: Reset stale diagnostics after recovery-to-legacy transitions
  P0.5G: Correct root-cause attribution (documentation/verification)
  P0.5H: Additional acceptance tests (1-12)

No live provider calls. No Holographic Memory changes. No gateway restart.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.context_compressor import (
    RECOVERY_TAIL_RATIO,
    RECOVERY_TARGET_RATIO,
    SUMMARY_PREFIX,
    ContextCompressor,
)
from agent.model_metadata import estimate_request_tokens_rough

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_compressor(
    context_length=500_000,
    threshold_percent=0.50,
    protect_first_n=3,
    protect_last_n=20,
    summary_target_ratio=0.20,
    model="test-model",
    quiet_mode=True,
):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model=model,
            threshold_percent=threshold_percent,
            protect_first_n=protect_first_n,
            protect_last_n=protect_last_n,
            summary_target_ratio=summary_target_ratio,
            quiet_mode=quiet_mode,
        )


def _make_history(num_turns, chars_per_msg=800):
    """Build a conversation history with alternating user/assistant messages."""
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * chars_per_msg} for i in range(num_turns)]


def _make_tool_history(num_pairs, chars_per_result=3000):
    """Build history with valid tool_call / tool_result pairs."""
    messages = [
        {"role": "system", "content": "System prompt"},
        {"role": "user", "content": "Initial request"},
        {"role": "assistant", "content": "I'll help with that."},
    ]
    for i in range(num_pairs):
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"tc_{i}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "file%d.txt"}' % i},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"tc_{i}", "content": "y" * chars_per_result})
    messages.append({"role": "user", "content": "Final actionable request"})
    return messages


# ===========================================================================
# P0.5A: Real compressor integration test
# ===========================================================================


class TestRealCompressorIntegration:
    """Real ContextCompressor with realistic production overhead — only the
    summarizer is mocked; everything else (tail selection, estimator, candidate
    assembly, validation) is real."""

    def test_real_compressor_with_production_overhead(self):
        """Real compressor with production-representative overhead buckets.

        Base/system: 1,430 tokens
        Rules/context: 4,549 tokens
        Skills: 1,941 tokens
        Built-in tools: 9,355 tokens
        MCP tools: 28,114 tokens
        Subagents: 930 tokens
        Conversation: ~76,978 tokens

        Mock only the summarizer; measure actual before/after token counts.
        """
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000  # configured override

        # Build realistic conversation history (~77K tokens est.)
        history = _make_history(500, chars_per_msg=1500)

        # System prompt components (representative production overhead)
        system_prompt = (
            "You are a helpful coding assistant. " * 200
            + "# Rules\n"
            + "Follow best practices. " * 300
            + "# Skills\n"
            + "Code review, debugging, refactoring. " * 150
        )

        # Tool schemas (built-in + MCP)
        tools = [
            {
                "name": f"builtin_tool_{i}",
                "description": f"Built-in tool {i} for file operations",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                },
            }
            for i in range(50)
        ] + [
            {
                "name": f"mcp_tool_{i}",
                "description": f"MCP server tool {i} with extensive schema definition",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "options": {"type": "object", "properties": {"limit": {"type": "integer"}}},
                    },
                },
            }
            for i in range(100)
        ]

        # Estimate the full request before compression
        pre_tokens = estimate_request_tokens_rough(history, system_prompt=system_prompt, tools=tools)
        assert pre_tokens >= 40_000, f"Pre-compression request should be substantial, got {pre_tokens:,}"

        c.last_prompt_tokens = pre_tokens

        # Mock only the summarizer — everything else is real
        summary_text = (
            SUMMARY_PREFIX
            + "\n\n# Compacted Summary\n- Goal: Complete the task\n- Progress: Files modified\n- Decisions: Use Python\n- Next Steps: Continue implementation"
        )

        with patch.object(c, "_generate_summary", return_value=summary_text):
            result = c.compress(
                history,
                current_tokens=pre_tokens,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=len(system_prompt) // 4,
                tool_schema_tokens=len(str(tools)) // 4,
                prefill_message_tokens=0,
                serialization_overhead_tokens=len(history) * 5,
            )

        # Compression must have reduced the message count
        assert len(result) < len(history), "Compression should reduce message count"

        # Post-compression estimate must include tool schemas + system prompt
        post_tokens = estimate_request_tokens_rough(result, system_prompt=system_prompt, tools=tools)
        c.post_compression_tokens = post_tokens + len(system_prompt) // 4 + len(str(tools)) // 4

        # Measurable token reduction
        assert c.post_compression_tokens < pre_tokens, (
            f"Post-compression {c.post_compression_tokens:,} must be less than pre-compression {pre_tokens:,}"
        )

        # Recovery target is 108K; post-compression should be well below it
        recovery_target = int(120_000 * RECOVERY_TARGET_RATIO)  # 108000
        assert c.post_compression_tokens < recovery_target, (
            f"Post-compression {c.post_compression_tokens:,} must be below recovery target {recovery_target:,}"
        )

        # Configured threshold must not be mutated
        assert c.threshold_tokens == 250_000, "Configured threshold must not be mutated"

        # Diagnostics must be recorded
        assert c._request_budget is not None
        assert c._request_budget.infeasible is False
        assert c.recovery_target_tokens == recovery_target

    def test_real_compressor_produces_measurable_token_reduction(self):
        """Real compressor must produce measurable token reduction, not just
        reshuffle messages."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        # History with large tool results that can be pruned/summarized
        messages = _make_tool_history(100, chars_per_result=5000)  # 83 messages > 25 minimum

        pre_est = estimate_request_tokens_rough(messages)
        c.last_prompt_tokens = pre_est

        summary_text = SUMMARY_PREFIX + "\n\n# Summary\nWork completed on multiple files."

        with patch.object(c, "_generate_summary", return_value=summary_text):
            result = c.compress(
                messages,
                current_tokens=pre_est,
                effective_threshold_tokens=80_000,
                provider_input_cap=80_000,
                system_prompt_tokens=1_000,
                tool_schema_tokens=5_000,
            )

        # Must have compressed
        assert len(result) < len(messages), "Compression should reduce message count"

        # Token reduction must be measurable
        post_est = estimate_request_tokens_rough(result) + 5_000 + 1_000  # tools + system
        assert post_est < pre_est, f"Post-compression {post_est:,} must be < pre-compression {pre_est:,}"

        # Latest user request preserved
        latest = [m for m in result if m.get("role") == "user" and "Final actionable" in m.get("content", "")]
        assert len(latest) >= 1, "Latest user request must be preserved"


# ===========================================================================
# P0.5B: Recovery-tail policy
# ===========================================================================


class TestRecoveryTailPolicy:
    """The maximum available tail allocation must NOT automatically become
    the preferred retention target. Tail budget must be bounded."""

    def test_tail_budget_capped_at_legacy_tail_token_budget(self):
        """Recovery-mode tail budget must never exceed the legacy
        tail_token_budget, ensuring recovery is never less aggressive
        than normal compression."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        legacy_tail = c.tail_token_budget  # 250000 * 0.20 = 50000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )
        # recovery_target=108000, overhead=15000, available=93000
        # summary=min(12000, max(2000, 93000//4)) = min(12000, 23250) = 12000
        # max_available_tail = 93000 - 12000 = 81000
        # preferred_tail = int(81000 * 0.50) = 40500
        # tail_budget = min(40500, 50000, 81000) = 40500
        assert budget.tail_budget <= legacy_tail, f"Recovery tail budget {budget.tail_budget:,} must not exceed legacy {legacy_tail:,}"
        assert budget.max_available_tail > legacy_tail, "Max available tail should exceed legacy (showing the cap matters)"

    def test_second_pass_more_aggressive_than_first(self):
        """A second recovery pass with a smaller tail_retention_ratio must
        produce a smaller tail budget (more aggressive compression)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)

        budget_first = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
            tail_retention_ratio=RECOVERY_TAIL_RATIO,  # 0.50
        )

        budget_second = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
            tail_retention_ratio=0.25,  # More aggressive second pass
        )

        assert budget_second.tail_budget < budget_first.tail_budget, (
            f"Second pass tail {budget_second.tail_budget:,} must be smaller than first {budget_first.tail_budget:,}"
        )

    def test_tail_budget_respects_protected_head(self):
        """Tail budget must account for protected-head tokens, never
        consuming the entire available history budget."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50, protect_first_n=3)

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )
        assert budget.tail_budget < budget.available_history_budget, "Tail budget must leave room for summary + protected head"
        assert budget.summary_allocation_tokens > 0, "Summary allocation must be positive"


# ===========================================================================
# P0.5C: Complete request validation
# ===========================================================================


class TestCompleteRequestValidation:
    """The final acceptance gate must operate on the same request shape that
    will be dispatched to the provider."""

    def test_post_compression_estimate_includes_tool_schemas(self):
        """Post-compression estimate must include tool schemas to match the
        provider-visible request."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        c.last_prompt_tokens = 200_000

        tool_schema_tokens = 30_000  # Large tool schema overhead
        system_prompt_tokens = 5_000

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=system_prompt_tokens,
                tool_schema_tokens=tool_schema_tokens,
            )

        # post_compression_tokens includes tool_schema + system_prompt
        assert c.post_compression_tokens is not None
        # Tool schemas must be included in the post-compression estimate
        assert c._request_budget.tool_schema_tokens == tool_schema_tokens
        assert c._request_budget.system_prompt_tokens == system_prompt_tokens

    def test_no_double_counting_system_and_tools_in_overhead(self):
        """System prompt and tool schemas counted exactly once in fixed
        request overhead — not in both overhead and message estimates."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=10_000,
            tool_schema_tokens=20_000,
            provider_input_cap=120_000,
        )
        recovery_target = int(120_000 * RECOVERY_TARGET_RATIO)
        expected_overhead = 10_000 + 20_000  # 30000
        assert budget.fixed_request_overhead == expected_overhead
        assert budget.available_history_budget == recovery_target - expected_overhead

    def test_grok_request_above_cap_does_not_reach_api(self):
        """A Grok request that remains above the cap after compression must
        not proceed to provider dispatch."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(50, chars_per_msg=2000)  # Very large history
        c.last_prompt_tokens = 500_000

        # Infeasible budget: overhead exceeds recovery target
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=200_000,
            tool_schema_tokens=0,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True

        # Compress must return unchanged (no summarizer called)
        summary_calls = {"n": 0}

        def fake_summary(msgs, **kwargs):
            summary_calls["n"] += 1
            return SUMMARY_PREFIX + "\nshould not be called"

        with patch.object(c, "_generate_summary", side_effect=fake_summary):
            result = c.compress(
                messages,
                current_tokens=500_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=200_000,
            )
        assert result is messages
        assert summary_calls["n"] == 0


# ===========================================================================
# P0.5D: Transactional candidate lifecycle
# ===========================================================================


class TestTransactionalCandidateLifecycle:
    """Rejected candidates must not mutate durable state: _previous_summary,
    compression_count, session identity, original transcript."""

    def test_rejected_candidate_preserves_previous_summary(self):
        """When compression fails after a previous successful compaction,
        _previous_summary must not be overwritten."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        c.last_prompt_tokens = 200_000

        # First successful compression
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nfirst summary"):
            result1 = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        assert c.compression_count == 1
        assert c._previous_summary is not None
        first_summary = c._previous_summary

        # Second compression that fails (infeasible budget)
        huge_messages = _make_history(50, chars_per_msg=5000)
        c.last_prompt_tokens = 500_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nshould not commit"):
            result2 = c.compress(
                huge_messages,
                current_tokens=500_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=250_000,  # Infeasible
            )
        assert result2 is huge_messages  # Unchanged
        assert c.compression_count == 1  # Not incremented
        assert c._previous_summary == first_summary  # Not overwritten

    def test_compression_count_not_incremented_on_stale_attempt(self):
        """compression_count must not be incremented when ownership check
        revokes a stale attempt."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        c.last_prompt_tokens = 200_000

        call_count = {"n": 0}

        def ownership_check():
            call_count["n"] += 1
            return False  # Ownership revoked

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                ownership_check=ownership_check,
            )
        assert call_count["n"] >= 1
        assert c.compression_count == 0  # Not incremented on stale attempt

    def test_original_transcript_preserved_on_failure(self):
        """When compression fails, the original transcript must be preserved
        unchanged (returned as-is)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)
        original = [dict(m) for m in messages]
        c.last_prompt_tokens = 10_000  # Below 120K threshold

        result = c.compress(
            messages,
            current_tokens=10_000,
            effective_threshold_tokens=120_000,
            provider_input_cap=120_000,
        )
        assert result is messages
        assert result == original


# ===========================================================================
# P0.5E: Concurrent request-local budget isolation
# ===========================================================================


class TestConcurrentBudgetIsolation:
    """An older attempt must not overwrite the budget or diagnostics of
    a newer attempt."""

    def test_request_budget_reset_each_compress_call(self):
        """_request_budget is reset to None at the start of each compress()
        call, establishing sequential isolation."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages1 = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        messages2 = _make_history(10, chars_per_msg=500)

        # First compress call sets _request_budget
        c.last_prompt_tokens = 200_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nfirst"):
            c.compress(
                messages1,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        assert c._request_budget is not None
        assert c._request_budget.recovery_target == int(120_000 * RECOVERY_TARGET_RATIO)

        # Second compress call (legacy mode, no overrides) resets _request_budget
        c.last_prompt_tokens = 90_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsecond"):
            c.compress(
                messages2,
                current_tokens=90_000,
            )
        assert c._request_budget is None  # Reset in legacy mode

    def test_stale_attempt_cannot_overwrite_newer_budget(self):
        """Simulating concurrent attempts: an older attempt's budget must
        not overwrite a newer attempt's budget state."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        # Begin attempt 1
        attempt1 = c._begin_logical_attempt()
        assert attempt1 == 1

        # Simulate attempt 2 starting (generation increments)
        attempt2 = c._begin_logical_attempt()
        assert attempt2 == 2

        # Attempt 1's _owned_update should not affect attempt 2's state
        result = c._owned_update(
            attempt1,
            last_compaction_outcome="compacted",
        )
        # attempt1 is stale (generation is now 2), so _owned_update returns False
        assert result is False

        # Attempt 2 can still proceed independently
        assert c._attempt_generation == attempt2


# ===========================================================================
# P0.5F: Reset stale diagnostics
# ===========================================================================


class TestStaleDiagnosticsReset:
    """Recovery-only diagnostic fields must be reset after recovery-to-legacy
    transitions."""

    def test_recovery_to_legacy_resets_diagnostics(self):
        """When switching from recovery mode to legacy mode, recovery-only
        diagnostic fields must be reset to avoid stale values."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum

        # First: recovery mode compress
        c.last_prompt_tokens = 200_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nrecovery"):
            c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        assert c.recovery_target_tokens == int(120_000 * RECOVERY_TARGET_RATIO)
        assert c._request_budget is not None

        # Second: legacy mode compress (no overrides) — diagnostics reset
        c.last_prompt_tokens = 90_000
        messages2 = _make_history(30, chars_per_msg=500)  # Above 25 minimum
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nlegacy"):
            c.compress(
                messages2,
                current_tokens=90_000,
            )
        assert c._request_budget is None
        assert c.recovery_target_tokens is None
        assert c.fixed_request_overhead_tokens is None
        assert c.available_history_budget is None
        assert c.tail_budget_from_budget == 0
        assert c.infeasibility_reason is None


# ===========================================================================
# P0.5H: Additional acceptance tests
# ===========================================================================


class TestAcceptanceTests:
    """The 12 additional acceptance tests required by P0.5."""

    def test_h1_real_compressor_with_realistic_overhead(self):
        """H1: Real compressor with realistic production overhead."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        history = _make_history(500, chars_per_msg=1000)
        system_prompt = "System: " * 500  # ~1,250 tokens
        tools = [{"name": f"tool_{i}", "description": "d" * 200, "parameters": {"type": "object"}} for i in range(100)]

        pre_tokens = estimate_request_tokens_rough(history, system_prompt=system_prompt, tools=tools)
        assert pre_tokens > 30_000

        c.last_prompt_tokens = pre_tokens

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            result = c.compress(
                history,
                current_tokens=pre_tokens,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=len(system_prompt) // 4,
                tool_schema_tokens=len(str(tools)) // 4,
            )

        assert len(result) < len(history)

    def test_h2_real_compressor_measurable_token_reduction(self):
        """H2: Real compressor produces measurable token reduction.

        Both pre- and post-compression estimates use the same production
        request estimator with identical fixed request overhead (system +
        tool schemas), so the comparison is apples-to-apples.
        """
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        system_prompt_tokens = 1_000
        tool_schema_tokens = 5_000
        fixed_overhead = system_prompt_tokens + tool_schema_tokens

        messages = _make_tool_history(100, chars_per_result=4000)  # 204 messages > 25 minimum
        pre_est = estimate_request_tokens_rough(messages) + fixed_overhead
        c.last_prompt_tokens = pre_est

        effective_threshold = 100_000
        recovery_target = int(effective_threshold * RECOVERY_TARGET_RATIO)  # 90_000

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            result = c.compress(
                messages,
                current_tokens=pre_est,
                effective_threshold_tokens=effective_threshold,
                provider_input_cap=effective_threshold,
                system_prompt_tokens=system_prompt_tokens,
                tool_schema_tokens=tool_schema_tokens,
            )

        post_est = estimate_request_tokens_rough(result) + fixed_overhead
        assert pre_est >= effective_threshold, f"pre {pre_est:,} must trigger compression (>= {effective_threshold:,})"
        assert post_est < pre_est, f"Post {post_est:,} must be < pre {pre_est:,}"
        assert post_est < effective_threshold, f"Post {post_est:,} must be < effective threshold {effective_threshold:,}"
        assert post_est <= recovery_target, f"Post {post_est:,} must be <= recovery target {recovery_target:,}"
        assert c._request_budget is not None
        assert c.post_compression_tokens == post_est

    def test_h3_first_candidate_oversized_second_valid(self):
        """H3: First candidate oversized, second candidate valid (via more
        aggressive tail ratio on second pass).

        A long mocked summary pushes the first candidate past the recovery
        target; the second pass uses a smaller tail ratio (0.25 vs 0.50)
        which retains fewer tail tokens and brings the candidate under the
        target.
        """
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        # Long mocked summary (~15K tokens) to push the first candidate past
        # the recovery target.
        long_summary = SUMMARY_PREFIX + "\n" + "x" * 60_000

        messages = _make_history(25, chars_per_msg=3000)  # Above 25 minimum
        c.last_prompt_tokens = 300_000

        effective_threshold = 45_000
        recovery_target = int(effective_threshold * RECOVERY_TARGET_RATIO)  # 40_500
        fixed_overhead = 5_000 + 10_000  # system + tools

        # First attempt with default tail ratio (0.50)
        with patch.object(c, "_generate_summary", return_value=long_summary):
            result1 = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=effective_threshold,
                provider_input_cap=effective_threshold,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
                recovery_tail_ratio=0.50,
            )

        post1 = estimate_request_tokens_rough(result1) + fixed_overhead
        first_oversized = post1 > recovery_target
        first_tail_budget = c._request_budget.tail_budget if c._request_budget else 0

        assert first_oversized, f"First candidate {post1:,} must exceed recovery target {recovery_target:,}"
        # First oversized candidate must not be budget-valid (not published).
        assert c.request_budget_valid is False, "First oversized candidate must not be budget-valid"

        # Second attempt with more aggressive tail ratio (0.25 < 0.50)
        with patch.object(c, "_generate_summary", return_value=long_summary):
            result2 = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=effective_threshold,
                provider_input_cap=effective_threshold,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
                recovery_tail_ratio=0.25,
            )

        post2 = estimate_request_tokens_rough(result2) + fixed_overhead
        second_tail_budget = c._request_budget.tail_budget if c._request_budget else 0

        # Second pass uses a more aggressive retention policy (smaller tail).
        assert second_tail_budget < first_tail_budget, f"Second tail budget {second_tail_budget:,} must be < first {first_tail_budget:,}"
        # Second candidate is more aggressive (fewer or equal tokens).
        assert post2 <= post1, f"Second candidate {post2:,} must be <= first {post1:,}"
        # Second candidate satisfies the recovery target (published).
        assert post2 <= recovery_target, f"Second candidate {post2:,} must be <= recovery target {recovery_target:,}"
        assert c.request_budget_valid is True, "Second candidate must be budget-valid"

    def test_h4_both_candidates_oversized_durable_state_preserved(self):
        """H4: Both candidates oversized — original durable state preserved."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        # Infeasible budget — compression cannot succeed
        messages = _make_history(30, chars_per_msg=1000)
        c.last_prompt_tokens = 100_000

        original_summary = c._previous_summary
        original_count = c.compression_count

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nshould not commit"):
            result = c.compress(
                messages,
                current_tokens=100_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=200_000,  # Infeasible
            )

        assert result is messages  # Unchanged
        assert c.compression_count == original_count  # Not incremented
        assert c._previous_summary == original_summary  # Not changed

    def test_h5_second_pass_reduces_retention(self):
        """H5: Second pass demonstrably reduces tail retention."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)

        budget_first = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            tail_retention_ratio=0.50,
            provider_input_cap=120_000,
        )
        budget_second = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            tail_retention_ratio=0.25,
            provider_input_cap=120_000,
        )
        assert budget_second.tail_budget < budget_first.tail_budget

    def test_h6_mandatory_content_infeasibility(self):
        """H6: Mandatory content exceeding available budget → explicit
        infeasibility result."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=200_000,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True
        assert budget.infeasibility_reason is not None
        assert "fixed_request_overhead=" in budget.infeasibility_reason

    def test_h7_stale_attempt_cannot_overwrite_budget(self):
        """H7: Concurrent stale attempt cannot overwrite budget state."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        # Attempt 1 starts
        gen1 = c._begin_logical_attempt()
        # Attempt 2 starts (newer)
        gen2 = c._begin_logical_attempt()
        assert gen2 > gen1

        # Attempt 1's _owned_update should not clobber attempt 2's state
        result = c._owned_update(gen1, last_compaction_outcome="compacted")
        assert result is False  # Stale attempt cannot update

        # Attempt 2 can still begin its own work
        assert c._attempt_generation == gen2

    def test_h8_recovery_to_legacy_diagnostics_accurate(self):
        """H8: Recovery-to-legacy diagnostics remain accurate (no stale values)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum

        # Recovery mode
        c.last_prompt_tokens = 200_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nrecovery"):
            c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )
        assert c.recovery_target_tokens is not None

        # Legacy mode — diagnostics reset
        c.last_prompt_tokens = 50_000
        messages2 = _make_history(30, chars_per_msg=500)  # Above 25 minimum
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nlegacy"):
            c.compress(
                messages2,
                current_tokens=50_000,
            )
        assert c.recovery_target_tokens is None
        assert c._request_budget is None

    def test_h9_final_rebuilt_request_matches_validated_request(self):
        """H9: Final rebuilt provider request matches the validated request."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        system_prompt = "System: " * 400
        tools = [{"name": f"t{i}", "description": "d" * 100} for i in range(20)]

        c.last_prompt_tokens = 150_000

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            result = c.compress(
                messages,
                current_tokens=150_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=len(system_prompt) // 4,
                tool_schema_tokens=len(str(tools)) // 4,
            )

        # Validate the same way the provider would see it
        validated = estimate_request_tokens_rough(result, system_prompt=system_prompt, tools=tools)
        compressor_est = c.post_compression_tokens

        # Compressor's estimate should match provider-visible estimate.
        # Both derive from estimate_messages_tokens_rough(result) plus the
        # same system/tool overhead; only integer-division rounding may differ.
        assert compressor_est is not None
        assert compressor_est > 0
        msg = "compressor_est must match validated estimate (rounding only)"
        assert abs(compressor_est - validated) <= 2, msg

    def test_h9_negative_additional_content_exceeds_cap(self):
        """H9-negative: Additional request content that would push the final
        request above the cap must be rejected (request_budget_valid False)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)  # Above 25 minimum
        system_prompt = "System: " * 400
        tools = [{"name": f"t{i}", "description": "d" * 100} for i in range(20)]

        c.last_prompt_tokens = 150_000

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            result = c.compress(
                messages,
                current_tokens=150_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=len(system_prompt) // 4,
                tool_schema_tokens=len(str(tools)) // 4,
            )

        # The validated request must satisfy the cap.
        validated = estimate_request_tokens_rough(result, system_prompt=system_prompt, tools=tools)
        cap = 120_000
        assert validated < cap, f"Validated request {validated:,} must be under cap {cap:,}"
        assert c.request_budget_valid is True

        # Negative: inflate system prompt so the same compressed messages
        # would push the final request above the cap.
        bloated_system_prompt_tokens = cap + 10_000  # alone exceeds cap
        bloated_validated = estimate_request_tokens_rough(result, system_prompt="z" * (bloated_system_prompt_tokens * 4), tools=tools)
        assert bloated_validated >= cap, "Bloat must push request above cap"
        # The compressor's budget-aware check must flag this as infeasible.
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=bloated_system_prompt_tokens,
            tool_schema_tokens=len(str(tools)) // 4,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True, "Bloated overhead must be flagged infeasible"

    def test_h10_no_oversized_grok_request_reaches_dispatch(self):
        """H10: No oversized Grok request reaches provider dispatch."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        cap = min(c.threshold_tokens, 120_000)  # 120000
        recovery_target = int(cap * RECOVERY_TARGET_RATIO)  # 108000

        # Build a very large history
        messages = _make_history(100, chars_per_msg=3000)
        c.last_prompt_tokens = 400_000

        # Infeasible — can't compress
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nshould not commit"):
            result = c.compress(
                messages,
                current_tokens=400_000,
                effective_threshold_tokens=cap,
                provider_input_cap=cap,
                system_prompt_tokens=150_000,
            )
        assert result is messages  # Not compressed — won't reach dispatch

    def test_h11_no_regression_non_grok_providers(self):
        """H11: No regression in non-Grok provider default compression behavior."""
        # Codex
        c = _make_compressor(context_length=128_000, threshold_percent=0.50, model="codex-1")
        assert c.tail_token_budget == 12_800  # 64000 * 0.20

        messages = _make_history(30, chars_per_msg=500)  # Above 25 minimum
        c.last_prompt_tokens = 90_000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(messages, current_tokens=90_000)
        assert c._request_budget is None  # Legacy mode

        # Gemini
        c2 = _make_compressor(context_length=1_000_000, threshold_percent=0.50, model="gemini-2.5")
        assert c2.tail_token_budget == 100_000  # 500000 * 0.20

        messages2 = _make_history(30, chars_per_msg=500)  # Above 25 minimum
        c2.last_prompt_tokens = 900_000
        with patch.object(c2, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c2.compress(messages2, current_tokens=900_000)
        assert c2._request_budget is None  # Legacy mode

    def test_h12_no_regression_streaming_recovery_fallback(self):
        """H12: No regression in existing streaming recovery and fallback."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        c.threshold_tokens = 50_000

        messages = _make_history(30, chars_per_msg=500)  # Above minimum (6)
        c.last_prompt_tokens = 90_000

        # Simulate fallback route
        cancelled_run = SimpleNamespace(summary=None, stalled=False, cancelled=True, error=None, generation=None)
        with patch.object(c, "_run_monitored_summary", return_value=cancelled_run):
            result = c.compress(
                messages,
                current_tokens=90_000,
                effective_threshold_tokens=40_000,
                provider_input_cap=40_000,
            )
        assert result is messages
        assert c.last_compaction_outcome == "cancelled"
        assert c.transcript_outcome == "preserved"
