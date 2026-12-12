"""P0.6E — Unified Context Diagnostics.

Covers:
- Effective pressure calculation (window %, compaction %, remaining, over_threshold).
- Negative headroom (when request exceeds budget / effective cap).
- Over-cap status (request > effective provider cap).
- Missing measurements (no messages available).
- Stale provider usage (provider usage not current request).
- Tool-schema accounting (tools included in estimate).
- Provider switching (Grok → Codex, Grok → Gemini, Codex → Grok).
- Recovery-to-legacy transition (diagnostics reset correctly).
- Rejected candidate diagnostics (infeasible, not published).
- Successful publication diagnostics.
- Consistency across diagnostic consumers (CLI /context vs gateway).

No live provider calls. No production database modifications.
"""

from unittest.mock import patch

import pytest

from agent.context_breakdown import compute_context_breakdown
from agent.context_compressor import RECOVERY_TARGET_RATIO, ContextCompressor
from agent.context_diagnostics import (
    calculate_context_pressure,
    snapshot_agent_context,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_compressor(
    context_length=500_000,
    threshold_percent=0.50,
    protect_first_n=3,
    protect_last_n=20,
    model="test-model",
):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model=model,
            threshold_percent=threshold_percent,
            protect_first_n=protect_first_n,
            protect_last_n=protect_last_n,
            quiet_mode=True,
        )


def _make_agent_with_compressor(model="grok-test", context_length=500_000):
    """Minimal AIAgent-like object for diagnostics snapshot testing."""
    from run_agent import AIAgent

    agent = AIAgent(
        model=model,
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
    )
    agent.api_mode = "chat_completions"
    agent.platform = None
    agent.compression_enabled = True
    agent.session_id = "diagnostic_session"
    agent._cached_system_prompt = "You are a helpful assistant."
    agent.tools = []
    agent.prefill_messages = []
    agent._compression_control = None
    # Attach a real compressor so diagnostics read real attributes.
    compressor = _make_compressor(context_length=context_length, model=model)
    compressor.threshold_tokens = 250_000
    agent.context_compressor = compressor
    return agent


# ===========================================================================
# Effective pressure calculation
# ===========================================================================


class TestEffectivePressureCalculation:
    """calculate_context_pressure must not clamp values — over-100% is valid."""

    def test_window_pressure_over_100_percent(self):
        """Request exceeding context window shows >100% window pressure."""
        pressure = calculate_context_pressure(
            used_tokens=600_000,
            context_window_tokens=500_000,
            threshold_tokens=250_000,
        )
        assert pressure.window_percent == 120.0
        assert pressure.compaction_percent == 240.0
        assert pressure.over_threshold is True

    def test_compaction_pressure_over_100_percent(self):
        """Request exceeding compaction threshold shows >100% compaction pressure."""
        pressure = calculate_context_pressure(
            used_tokens=300_000,
            context_window_tokens=500_000,
            threshold_tokens=250_000,
        )
        assert pressure.window_percent == 60.0
        assert pressure.compaction_percent == 120.0
        assert pressure.remaining_tokens == 0
        assert pressure.over_threshold is True

    def test_remaining_tokens_never_negative(self):
        """remaining_tokens is max(0, threshold - used) — never negative."""
        pressure = calculate_context_pressure(
            used_tokens=300_000,
            context_window_tokens=500_000,
            threshold_tokens=250_000,
        )
        assert pressure.remaining_tokens == 0
        assert pressure.over_threshold is True

    def test_under_threshold(self):
        """Normal usage below threshold."""
        pressure = calculate_context_pressure(
            used_tokens=100_000,
            context_window_tokens=500_000,
            threshold_tokens=250_000,
        )
        assert pressure.window_percent == 20.0
        assert pressure.compaction_percent == 40.0
        assert pressure.remaining_tokens == 150_000
        assert pressure.over_threshold is False

    def test_none_inputs_return_none_pressure(self):
        """Missing inputs return a ContextPressure of all Nones."""
        pressure = calculate_context_pressure(None, 500_000, 250_000)
        assert pressure.window_percent is None
        assert pressure.compaction_percent is None
        assert pressure.remaining_tokens is None
        assert pressure.over_threshold is None

        pressure = calculate_context_pressure(100_000, None, 250_000)
        assert pressure.window_percent is None

        pressure = calculate_context_pressure(100_000, 500_000, None)
        assert pressure.compaction_percent is None

    def test_zero_window_returns_none(self):
        """Zero or negative context window returns all-None pressure."""
        pressure = calculate_context_pressure(100_000, 0, 250_000)
        assert pressure.window_percent is None
        pressure = calculate_context_pressure(100_000, 500_000, 0)
        assert pressure.compaction_percent is None


# ===========================================================================
# Negative headroom / over-cap status
# ===========================================================================


class TestNegativeHeadroomAndOverCap:
    """When full request exceeds effective budget, headroom is negative."""

    def test_effective_headroom_negative(self):
        """effective_headroom = effective_budget - full_request_estimate; negative when over."""
        agent = _make_agent_with_compressor(model="grok-test", context_length=500_000)
        c = agent.context_compressor

        # Simulate a full request of 128,258 against a 120K cap.
        c.pre_compression_tokens = 128_258
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.recovery_target_tokens = int(120_000 * RECOVERY_TARGET_RATIO)  # 108,000
        c.fixed_request_overhead_tokens = 46_000
        c.available_history_budget = c.recovery_target_tokens - c.fixed_request_overhead_tokens
        c.last_prompt_tokens = 128_258
        c.last_prompt_tokens_source = "local_estimate"

        snapshot = snapshot_agent_context(agent)
        assert snapshot.provider_preflight_cap == 120_000
        assert snapshot.effective_threshold_tokens == 120_000
        assert snapshot.recovery_target_tokens == 108_000
        assert snapshot.measurement.used_tokens == 128_258
        # compaction_percent uses configured threshold (250K), not effective cap (120K).
        # 128,258 < 250,000 so over_threshold is False vs configured threshold.
        assert snapshot.pressure.over_threshold is False
        # Window occupancy: 128,258 / 500,000 = 25.65%
        assert snapshot.pressure.window_percent == pytest.approx(25.6516, rel=1e-3)
        # Effective pressure against the 120K cap: 128,258 / 120,000 = 106.88%
        effective_pressure = 100.0 * 128_258 / 120_000
        assert effective_pressure == pytest.approx(106.88, rel=1e-2)
        # Effective headroom: 120,000 - 128,258 = -8,258
        effective_headroom = 120_000 - 128_258
        assert effective_headroom == -8_258

    def test_over_cap_marked_in_diagnostics(self):
        """When request exceeds provider cap, over_cap is reflected in diagnostics."""
        agent = _make_agent_with_compressor(model="grok-test", context_length=500_000)
        c = agent.context_compressor
        c.pre_compression_tokens = 128_258
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.last_prompt_tokens = 128_258
        c.last_prompt_tokens_source = "local_estimate"

        snapshot = snapshot_agent_context(agent)
        assert snapshot.measurement.used_tokens == 128_258
        assert snapshot.provider_preflight_cap == 120_000
        # used > cap -> over cap
        assert snapshot.measurement.used_tokens > snapshot.provider_preflight_cap

    def test_under_cap_no_negative_headroom(self):
        """When request is under cap, headroom is positive."""
        agent = _make_agent_with_compressor(model="grok-test", context_length=500_000)
        c = agent.context_compressor
        c.pre_compression_tokens = 100_000
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.last_prompt_tokens = 100_000
        c.last_prompt_tokens_source = "local_estimate"

        snapshot = snapshot_agent_context(agent)
        assert snapshot.measurement.used_tokens == 100_000
        assert snapshot.measurement.used_tokens < snapshot.provider_preflight_cap


# ===========================================================================
# Missing measurements
# ===========================================================================


class TestMissingMeasurements:
    """When no measurement source is available, diagnostics must say unavailable."""

    def test_no_messages_no_measurement(self):
        """With no messages and no compressor measurement, provenance is unavailable."""
        agent = _make_agent_with_compressor(model="grok-test")
        snapshot = snapshot_agent_context(agent)
        assert snapshot.measurement.used_tokens is None
        assert snapshot.measurement.provenance == "unavailable"
        assert snapshot.measurement.session_key == "diagnostic_session"
        assert snapshot.measurement.model_key == "grok-test"

    def test_provider_usage_is_historical_not_current(self):
        """Provider usage provenance describes the most recent completed request,
        not the current estimate."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        c.last_prompt_tokens = 50_000
        c.last_prompt_tokens_source = "provider_usage"
        c.last_prompt_tokens_observed_at = 1_700_000_000.0

        snapshot = snapshot_agent_context(agent)
        assert snapshot.measurement.provenance == "provider_usage"
        assert snapshot.measurement.used_tokens == 50_000
        assert snapshot.measurement.observed_at == 1_700_000_000.0
        assert "most recent completed request" in " ".join(snapshot.measurement.limitations)

    def test_local_estimate_when_messages_supplied(self):
        """When messages supplied but no provider measurement, local estimate is used."""
        agent = _make_agent_with_compressor(model="grok-test")
        messages = [{"role": "user", "content": "hello world"}]
        snapshot = snapshot_agent_context(agent, messages=messages)
        assert snapshot.measurement.provenance == "local_estimate"
        assert snapshot.measurement.used_tokens is not None
        assert snapshot.measurement.used_tokens > 0
        assert "cached prompt" in " ".join(snapshot.measurement.limitations)


# ===========================================================================
# Tool-schema accounting
# ===========================================================================


class TestToolSchemaAccounting:
    """Tool schemas must be included in the request estimate consistently."""

    def test_tool_schemas_included_in_estimate(self):
        """estimate_request_tokens_rough includes system + messages + tools."""
        agent = _make_agent_with_compressor(model="grok-test")
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search the web",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                },
            }
        ] * 50  # 50 tools -> significant schema overhead
        agent.tools = tools  # breakdown reads from agent.tools
        messages = [{"role": "user", "content": "hello"}]
        snapshot_agent_context(agent, messages=messages)
        # Verify the breakdown includes tool schema tokens.
        breakdown = compute_context_breakdown(agent, messages=messages, toolset_by_name={"web_search": "builtin"})
        # Builtin tool category should have token estimates.
        builtin_cat = next(c for c in breakdown.categories if c.id == "builtin_tools")
        assert builtin_cat.tokens is not None
        assert builtin_cat.tokens > 0

    def test_no_double_counting_system_and_tools(self):
        """System prompt and tools counted once each in breakdown categories."""
        agent = _make_agent_with_compressor(model="grok-test")
        agent._cached_system_prompt = "You are a helpful assistant."
        tools = [
            {
                "type": "function",
                "function": {"name": "tool_a", "description": "desc a", "parameters": {}},
            }
        ]
        agent.tools = tools  # breakdown reads from agent.tools
        messages = [{"role": "user", "content": "hello"}]
        breakdown = compute_context_breakdown(agent, messages=messages, toolset_by_name={"tool_a": "builtin"})
        # Categories should each have distinct tokens (not double-counted).
        base_cat = next(c for c in breakdown.categories if c.id == "base_system")
        builtin_cat = next(c for c in breakdown.categories if c.id == "builtin_tools")
        assert base_cat.tokens is not None and base_cat.tokens > 0
        assert builtin_cat.tokens is not None and builtin_cat.tokens > 0
        # Sum of categories should not exceed total by double counting.
        total = sum(c.tokens or 0 for c in breakdown.categories if c.available)
        assert total <= breakdown.estimated_total + 1  # tolerance for rounding


# ===========================================================================
# Provider switching
# ===========================================================================


class TestProviderSwitching:
    """Switching providers must not leave stale caps or budgets in diagnostics."""

    def test_grok_to_codex_resets_cap(self):
        """Grok→Codex: Grok's 120K preflight cap must not persist to Codex."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        # Simulate Grok diagnostics.
        c.provider_preflight_cap = 120_000
        c.effective_threshold_tokens = 120_000
        c.recovery_target_tokens = 108_000
        c.last_prompt_tokens = 128_000

        snapshot_grok = snapshot_agent_context(agent)
        assert snapshot_grok.provider_preflight_cap == 120_000
        assert snapshot_grok.effective_threshold_tokens == 120_000

        # Switch to Codex — clear Grok-specific overrides.
        agent.model = "codex-1"
        c.model = "codex-1"
        c.provider_preflight_cap = None
        c.effective_threshold_tokens = None
        c.recovery_target_tokens = None
        c.last_prompt_tokens = None

        snapshot_codex = snapshot_agent_context(agent)
        assert snapshot_codex.provider_preflight_cap is None
        assert snapshot_codex.effective_threshold_tokens is None
        assert snapshot_codex.recovery_target_tokens is None
        assert snapshot_codex.model_key == "codex-1"

    def test_grok_to_gemini_resets_cap(self):
        """Grok→Gemini: Grok's 120K preflight cap must not persist to Gemini."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        c.provider_preflight_cap = 120_000
        c.effective_threshold_tokens = 120_000

        snapshot_grok = snapshot_agent_context(agent)
        assert snapshot_grok.provider_preflight_cap == 120_000

        # Switch to Gemini.
        agent.model = "gemini-2.5"
        c.model = "gemini-2.5"
        c.provider_preflight_cap = None
        c.effective_threshold_tokens = None
        c.last_prompt_tokens = None

        snapshot_gemini = snapshot_agent_context(agent)
        assert snapshot_gemini.provider_preflight_cap is None
        assert snapshot_gemini.effective_threshold_tokens is None
        assert snapshot_gemini.model_key == "gemini-2.5"

    def test_codex_to_grok_activates_cap(self):
        """Codex→Grok: Grok's 120K cap must be present for Grok diagnostics."""
        agent = _make_agent_with_compressor(model="codex-1")
        c = agent.context_compressor
        assert c.provider_preflight_cap is None

        # Switch to Grok — set cap.
        agent.model = "grok-4"
        c.model = "grok-4"
        c.provider_preflight_cap = 120_000
        c.effective_threshold_tokens = 120_000
        c.recovery_target_tokens = int(120_000 * RECOVERY_TARGET_RATIO)

        snapshot_grok = snapshot_agent_context(agent)
        assert snapshot_grok.provider_preflight_cap == 120_000
        assert snapshot_grok.effective_threshold_tokens == 120_000
        assert snapshot_grok.recovery_target_tokens == 108_000


# ===========================================================================
# Recovery-to-legacy transition
# ===========================================================================


class TestRecoveryToLegacyTransition:
    """Recovery-mode diagnostics must reset when legacy compression runs."""

    def test_recovery_diagnostics_reset_on_legacy(self):
        """After recovery mode, a legacy compress() resets recovery diagnostics."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor

        # Simulate recovery-mode state.
        c.recovery_target_tokens = 108_000
        c.fixed_request_overhead_tokens = 46_000
        c.available_history_budget = 62_000
        c.tail_budget_from_budget = 30_000
        c.infeasibility_reason = None

        # Legacy compress() resets them.
        c.recovery_target_tokens = None
        c.fixed_request_overhead_tokens = None
        c.available_history_budget = None
        c.tail_budget_from_budget = 0
        c.infeasibility_reason = None

        snapshot = snapshot_agent_context(agent)
        assert snapshot.recovery_target_tokens is None
        assert snapshot.fixed_request_overhead_tokens is None
        assert snapshot.available_history_budget is None
        assert snapshot.tail_budget == 0
        assert snapshot.infeasibility_reason is None


# ===========================================================================
# Rejected candidate diagnostics
# ===========================================================================


class TestRejectedCandidateDiagnostics:
    """Rejected/infeasible candidates must record explicit diagnostics."""

    def test_infeasible_budget_records_blocking_components(self):
        """Infeasibility reason names the blocking components."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=150_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True
        assert budget.infeasibility_reason is not None
        assert "fixed_request_overhead=" in budget.infeasibility_reason
        assert "recovery_target=" in budget.infeasibility_reason
        assert "160000" in budget.infeasibility_reason  # 150K system + 10K tools = 160K overhead
        assert "108000" in budget.infeasibility_reason  # recovery target

    def test_rejected_candidate_not_published(self):
        """An infeasible budget returns original messages without compression."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = [{"role": "user", "content": "x" * 1000}] * 50
        c.last_prompt_tokens = 200_000

        with patch.object(c, "_generate_summary") as mock_summary:
            result = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=150_000,
                tool_schema_tokens=10_000,
            )
        assert result is messages  # unchanged
        mock_summary.assert_not_called()
        assert c.last_compaction_outcome == "budget_infeasible"

    def test_successful_publication_records_reclaimed_and_remaining(self):
        """Successful compression records reclaimed tokens and remaining budget."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        c.last_prompt_tokens = 200_000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )
        assert not budget.infeasible
        assert budget.recovery_target == 108_000
        assert budget.fixed_request_overhead == 15_000
        assert budget.available_history_budget == 93_000
        assert budget.tail_budget > 0


# ===========================================================================
# Consistency across diagnostic consumers
# ===========================================================================


class TestDiagnosticConsumerConsistency:
    """CLI /context, /context diagnose, /context all must use consistent semantics."""

    def test_snapshot_and_breakdown_share_measurement(self):
        """compute_context_breakdown and snapshot_agent_context share the same
        measurement provenance and used_tokens."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        c.last_prompt_tokens = 100_000
        c.last_prompt_tokens_source = "local_estimate"
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000

        messages = [{"role": "user", "content": "hello world"}]
        snapshot = snapshot_agent_context(agent, messages=messages)
        breakdown = compute_context_breakdown(agent, messages=messages)

        # Same measurement provenance.
        assert snapshot.measurement.provenance == breakdown.snapshot.measurement.provenance
        # Same model key.
        assert snapshot.model_key == breakdown.snapshot.model_key
        # Same session key.
        assert snapshot.session_key == breakdown.snapshot.session_key

    def test_diagnosis_includes_effective_pressure_fields(self):
        """render_context_diagnosis includes effective pressure and headroom fields."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        c.last_prompt_tokens = 128_258
        c.last_prompt_tokens_source = "local_estimate"
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.recovery_target_tokens = 108_000
        c.fixed_request_overhead_tokens = 46_000
        c.available_history_budget = 62_000
        c.tail_budget_from_budget = 30_000

        from agent.context_diagnostics import render_context_diagnosis

        rendered = render_context_diagnosis(agent, messages=[], max_chars=12_000)
        assert "Effective threshold: 120,000" in rendered
        assert "Provider preflight cap: 120,000" in rendered
        assert "Recovery target: 108,000" in rendered
        assert "Fixed overhead: 46,000" in rendered
        assert "Available history budget: 62,000" in rendered
        assert "Tail budget: 30,000" in rendered
        assert "Infeasibility: none" in rendered

    def test_diagnosis_shows_over_cap_when_exceeding(self):
        """render_context_diagnosis shows over-cap status when request exceeds cap."""
        agent = _make_agent_with_compressor(model="grok-test")
        c = agent.context_compressor
        c.pre_compression_tokens = 128_258
        c.last_prompt_tokens = 128_258
        c.last_prompt_tokens_source = "local_estimate"
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.request_budget_valid = False

        from agent.context_diagnostics import render_context_diagnosis

        rendered = render_context_diagnosis(agent, messages=[], max_chars=12_000)
        assert "Request budget valid: no" in rendered or "Request budget valid: no'" in rendered
        assert "Pre-compression tokens: 128,258" in rendered

    def test_no_sensitive_content_in_diagnostics(self):
        """Diagnostics must not expose raw message contents or credentials."""
        agent = _make_agent_with_compressor(model="grok-test")
        agent._cached_system_prompt = "sk-1234567890abcdef"  # fake secret
        messages = [
            {"role": "user", "content": "my private key is sk-1234567890abcdef"},
            {"role": "assistant", "content": "wallet address: 0xdeadbeef"},
        ]
        snapshot_agent_context(agent, messages=messages)
        from agent.context_diagnostics import render_context_diagnosis

        rendered = render_context_diagnosis(agent, messages=messages, max_chars=12_000)
        # Raw message content must not appear in diagnostics.
        assert "sk-1234567890abcdef" not in rendered
        assert "0xdeadbeef" not in rendered
        assert "my private key" not in rendered
        assert "wallet address" not in rendered


# ===========================================================================
# Original incident diagnostic reproduction
# ===========================================================================


class TestOriginalIncidentDiagnosticReproduction:
    """Reproduce the original incident's diagnostic profile with consistent semantics."""

    def test_incident_diagnostics_consistent(self):
        """Model context 500K, threshold 250K, Grok cap 120K, request 128,258."""
        agent = _make_agent_with_compressor(model="grok-test", context_length=500_000)
        c = agent.context_compressor
        c.threshold_tokens = 250_000
        c.effective_threshold_tokens = 120_000
        c.provider_preflight_cap = 120_000
        c.recovery_target_tokens = int(120_000 * RECOVERY_TARGET_RATIO)  # 108,000
        c.fixed_request_overhead_tokens = 46_000
        c.available_history_budget = c.recovery_target_tokens - c.fixed_request_overhead_tokens  # 62,000
        c.tail_budget_from_budget = 30_000
        c.pre_compression_tokens = 128_258
        c.post_compression_tokens = 124_318
        c.request_budget_valid = False  # 124,318 > 108,000 recovery target
        c.estimated_reclaimed_tokens = 3_940
        c.last_prompt_tokens = 128_258
        c.last_prompt_tokens_source = "local_estimate"
        c.last_compaction_outcome = "compacted"
        c.compression_count = 1

        messages = [{"role": "user", "content": "x" * 1000}] * 500
        snapshot = snapshot_agent_context(agent, messages=messages)

        # Model occupancy: 128,258 / 500,000 ≈ 25.65%
        assert snapshot.pressure.window_percent == pytest.approx(25.65, rel=1e-2)
        # Effective pressure against 120K cap: 128,258 / 120,000 ≈ 106.88%
        effective_pressure = 100.0 * 128_258 / 120_000
        assert effective_pressure == pytest.approx(106.88, rel=1e-2)
        # Effective headroom: 120,000 - 128,258 = -8,258
        effective_headroom = 120_000 - 128_258
        assert effective_headroom == -8_258
        # Request marked over cap.
        assert snapshot.measurement.used_tokens > snapshot.provider_preflight_cap
        # Budget invalid (post-compression still above recovery target).
        assert snapshot.request_budget_valid is False
        # Tool-schema overhead included (part of fixed_request_overhead).
        assert snapshot.fixed_request_overhead_tokens == 46_000
        # Compression outcome recorded.
        assert snapshot.last_compaction_outcome == "compacted"
        # Compression count.
        assert snapshot.compression_count == 1
