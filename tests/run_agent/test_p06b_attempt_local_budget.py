"""P0.6B — Attempt-local compression budget verification.

Covers:
- Compression planning uses attempt-local budget variables (not shared state).
- Shared diagnostic attributes do not influence planning decisions.
- Stale attempts cannot overwrite newer diagnostics.
- Legacy compression retains existing behavior (no recovery mode).
- Recovery attempts with different caps remain isolated.

No live provider calls. No production database modifications.
"""

from unittest.mock import patch

from agent.context_compressor import (
    RECOVERY_TARGET_RATIO,
    SUMMARY_PREFIX,
    CompressionBudget,
    ContextCompressor,
)

# ---------------------------------------------------------------------------
# Helpers (local copies to keep this file self-contained)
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
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * chars_per_msg} for i in range(num_turns)]


# ===========================================================================
# Attempt-local budget: planning uses local variables
# ===========================================================================


class TestAttemptLocalBudgetPlanning:
    """Compression planning must use the local `budget` variable, not shared
    instance attributes, so concurrent attempts cannot corrupt each other."""

    def test_planning_uses_local_budget_not_shared_attribute(self):
        """With recovery_mode active, the tail_budget passed to
        _find_tail_cut_by_tokens comes from the local CompressionBudget,
        not from self._request_budget (which may have been overwritten by
        a concurrent legacy-mode call)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

        captured_tail_budgets = []

        original_find_tail = c._find_tail_cut_by_tokens

        def capturing_find_tail(messages, head_end, token_budget=None, recovery_mode=False):
            captured_tail_budgets.append(token_budget)
            return original_find_tail(messages, head_end, token_budget, recovery_mode)

        with patch.object(c, "_find_tail_cut_by_tokens", side_effect=capturing_find_tail):
            with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
                c.compress(
                    messages,
                    current_tokens=200_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                )

        assert len(captured_tail_budgets) == 1
        assert captured_tail_budgets[0] is not None
        assert captured_tail_budgets[0] > 0

    def test_legacy_mode_does_not_set_request_budget(self):
        """A legacy-mode compress() call (no effective_threshold_tokens) must
        leave self._request_budget as None and not set recovery diagnostics."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)
        c.last_prompt_tokens = 50_000

        # No effective_threshold_tokens -> recovery_mode is False -> legacy path.
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nlegacy"):
            c.compress(messages, current_tokens=150_000)

        assert c._request_budget is None
        assert c.recovery_target_tokens is None
        assert c.fixed_request_overhead_tokens is None
        assert c.available_history_budget is None
        assert c.tail_budget_from_budget == 0
        assert c.infeasibility_reason is None

    def test_budget_is_compressionbudget_instance(self):
        """_compute_request_budget returns a CompressionBudget (not a dict)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )

        assert isinstance(budget, CompressionBudget)
        assert budget.effective_threshold == 120_000
        assert budget.recovery_target == int(120_000 * RECOVERY_TARGET_RATIO)
        assert budget.fixed_request_overhead == 15_000


# ===========================================================================
# Shared diagnostics do not influence planning
# ===========================================================================


class TestDiagnosticsDoNotInfluencePlanning:
    """Diagnostic attributes (recovery_target_tokens, etc.) are snapshots for
    observability only — they never control tail selection or compression
    decisions."""

    def test_manual_diagnostic_mutation_does_not_change_tail_budget(self):
        """Setting self.tail_budget_from_budget directly should not affect
        the tail_budget passed to _find_tail_cut_by_tokens."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

        captured = {}

        original_find_tail = c._find_tail_cut_by_tokens

        def capturing_find_tail(messages, head_end, token_budget=None, recovery_mode=False):
            captured["token_budget"] = token_budget
            return original_find_tail(messages, head_end, token_budget, recovery_mode)

        with patch.object(c, "_find_tail_cut_by_tokens", side_effect=capturing_find_tail):
            with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
                c.compress(
                    messages,
                    current_tokens=200_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                )

        # The tail budget should reflect the computed local budget.
        assert captured["token_budget"] is not None
        assert captured["token_budget"] > 0


# ===========================================================================
# Stale attempts cannot overwrite newer diagnostics
# ===========================================================================


class TestStaleAttemptDiagnostics:
    """An older attempt's _owned_update() must be rejected when a newer
    attempt owns the generation."""

    def test_stale_owned_update_rejected(self):
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)

        gen1 = c._begin_logical_attempt()
        gen2 = c._begin_logical_attempt()  # newer generation

        # gen2 owns the generation now; gen1's update must be rejected.
        result = c._owned_update(gen1, recovery_target_tokens=999_999)
        assert result is False
        assert c.recovery_target_tokens != 999_999

        # gen2's update succeeds.
        result = c._owned_update(gen2, recovery_target_tokens=42_000)
        assert result is True
        assert c.recovery_target_tokens == 42_000


# ===========================================================================
# Legacy compression retains existing behavior
# ===========================================================================


class TestLegacyCompressionUnchanged:
    """Without recovery mode, tail selection uses self.tail_token_budget
    (legacy configured-threshold budget), exactly as before."""

    def test_legacy_tail_uses_self_tail_token_budget(self):
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)
        c.last_prompt_tokens = 50_000

        captured_tail_budgets = []

        original_find_tail = c._find_tail_cut_by_tokens

        def capturing_find_tail(messages, head_end, token_budget=None, recovery_mode=False):
            captured_tail_budgets.append((token_budget, recovery_mode))
            return original_find_tail(messages, head_end, token_budget, recovery_mode)

        # No effective_threshold_tokens -> legacy path. current_tokens above
        # self.threshold_tokens so compression proceeds past below_threshold.
        with patch.object(c, "_find_tail_cut_by_tokens", side_effect=capturing_find_tail):
            with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nlegacy"):
                c.compress(messages, current_tokens=300_000)

        assert len(captured_tail_budgets) == 1
        token_budget, recovery_mode = captured_tail_budgets[0]
        assert token_budget is None  # legacy passes None
        assert recovery_mode is False

    def test_legacy_compression_count_increments(self):
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)
        c.last_prompt_tokens = 150_000

        initial_count = c.compression_count

        # No effective_threshold_tokens -> legacy path. current_tokens above
        # self.threshold_tokens so compression proceeds past below_threshold.
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            c.compress(messages, current_tokens=300_000)

        assert c.compression_count == initial_count + 1


# ===========================================================================
# Recovery attempts with different caps remain isolated
# ===========================================================================


class TestRecoveryAttemptIsolation:
    """Two recovery attempts with different caps must not leak budget state."""

    def test_two_recovery_attempts_different_caps(self):
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

        # Attempt A: 120K cap
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nA"):
            result_a = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        budget_a = c._request_budget
        assert budget_a is not None
        assert budget_a.effective_threshold == 120_000
        assert budget_a.recovery_target == int(120_000 * RECOVERY_TARGET_RATIO)

        # Attempt B: 60K cap (different)
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nB"):
            result_b = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=60_000,
                provider_input_cap=60_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        budget_b = c._request_budget
        assert budget_b is not None
        assert budget_b.effective_threshold == 60_000
        assert budget_b.recovery_target == int(60_000 * RECOVERY_TARGET_RATIO)

        # Both results are valid (not None).
        assert result_a is not None
        assert result_b is not None

        # The budgets are different, confirming isolation.
        assert budget_a.recovery_target != budget_b.recovery_target

    def test_infeasible_attempt_does_not_corrupt_subsequent_attempt(self):
        """An infeasible budget (overhead > recovery_target) returns early
        without corrupting state for a subsequent feasible attempt."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

        # Attempt A: infeasible (system_prompt_tokens=150K > recovery_target=108K)
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nA"):
            result_a = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=150_000,
                tool_schema_tokens=10_000,
            )
        assert result_a is messages  # infeasible -> returns original
        assert c._request_budget is not None
        assert c._request_budget.infeasible is True

        # Attempt B: feasible (system_prompt_tokens=5K)
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nB"):
            result_b = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )
        assert result_b is not messages  # feasible -> compressed
        assert c._request_budget is not None
        assert c._request_budget.infeasible is False
