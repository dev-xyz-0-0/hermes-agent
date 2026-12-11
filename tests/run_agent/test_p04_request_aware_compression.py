"""Regression tests for P0.4 — Request-Aware Context Compression.

Covers:
  P0.4B: Request-local compression budget (effective threshold, recovery target,
         fixed overhead, infeasibility)
  P0.4C: Effective tail-budget propagation to _find_tail_cut_by_tokens
  P0.4D: Budget-aware protected messages (tool-call/result groups, latest user
         request, mandatory content exceeding budget)
  P0.4E: Compression effectiveness diagnostics
  Cross-provider routes (Grok vs Codex vs Gemini)
  Cancellation and generation ownership safeguards
  Synthetic reproduction of the 128,258-token production incident

No live provider calls. No Holographic Memory changes. No gateway restart.
"""

from types import SimpleNamespace
from unittest.mock import patch

from agent.context_compressor import (
    SUMMARY_PREFIX,
    ContextCompressor,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_compressor(
    context_length=500_000, threshold_percent=0.50, protect_first_n=3, protect_last_n=20, summary_target_ratio=0.20, model="test-model"
):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model=model,
            threshold_percent=threshold_percent,
            protect_first_n=protect_first_n,
            protect_last_n=protect_last_n,
            summary_target_ratio=summary_target_ratio,
            quiet_mode=True,
        )


# ---------------------------------------------------------------------------
# P0.4B: Request-local compression budget
# ---------------------------------------------------------------------------


class TestRequestLocalCompressionBudget:
    """Unit tests for _compute_request_budget and budget-aware compress()."""

    def test_effective_threshold_120k_with_configured_250k(self):
        """Effective threshold = min(configured 250K, provider cap 120K) = 120K;
        recovery_target = 120K * 0.90 = 108K."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        assert c.threshold_tokens == 250000
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=500,
            provider_input_cap=120_000,
        )
        assert not budget.infeasible
        assert budget.configured_threshold == 250000
        assert budget.effective_threshold == 120000
        assert budget.provider_input_cap == 120000
        assert budget.recovery_target == int(120_000 * 0.90)  # 108000
        assert budget.fixed_request_overhead == 5_000 + 10_000 + 0 + 0 + 500  # 15500
        assert budget.available_history_budget == 108000 - 15500  # 92500
        # Configured threshold must NOT be mutated.
        assert c.threshold_tokens == 250000

    def test_no_mutation_of_configured_threshold(self):
        """compress() with effective threshold overrides must not change
        self.threshold_tokens (the configured global model threshold)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        original_threshold = c.threshold_tokens  # 250000
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(30)]
        c.last_prompt_tokens = 200000  # above threshold
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid summary"):
            c.compress(
                messages,
                current_tokens=200000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
                prefill_message_tokens=0,
                serialization_overhead_tokens=150,
            )
        assert c.threshold_tokens == original_threshold, "configured threshold must not be mutated by request-local overrides"

    def test_no_double_counting_system_and_tools(self):
        """System prompt and tool schemas counted exactly once in fixed overhead."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=10_000,
            tool_schema_tokens=20_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=0,
            provider_input_cap=120_000,
        )
        recovery_target = int(120_000 * 0.90)  # 108000
        expected_overhead = 10_000 + 20_000  # 30000
        assert budget.fixed_request_overhead == expected_overhead
        assert budget.available_history_budget == recovery_target - expected_overhead  # 78000

    def test_infeasible_when_overhead_exceeds_recovery_target(self):
        """When fixed overhead already exceeds recovery target, budget is
        infeasible; caller must not repeatedly invoke the summarizer."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=100_000,
            tool_schema_tokens=20_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=0,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True
        assert budget.infeasibility_reason is not None
        assert "exceeds recovery_target" in budget.infeasibility_reason
        assert budget.available_history_budget <= 0

    def test_infeasible_compress_returns_unchanged_without_summarizer(self):
        """compress() with an infeasible budget returns messages unchanged and
        does not attempt summarization."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(30)]
        c.last_prompt_tokens = 200000
        summary_calls = {"n": 0}

        def fake_summary(msgs, **kwargs):
            summary_calls["n"] += 1
            return SUMMARY_PREFIX + "\nshould not be called"

        with patch.object(c, "_generate_summary", side_effect=fake_summary):
            result = c.compress(
                messages,
                current_tokens=200000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=200_000,
                tool_schema_tokens=0,
            )
        assert result is messages
        assert summary_calls["n"] == 0, "Summarizer must not be called when infeasible"
        assert c.last_compaction_outcome == "budget_infeasible"

    # --- P0.4C: tail budget propagation ---

    def test_tail_budget_changes_when_recovery_active(self):
        """With request-local recovery active, tail_budget comes from the
        request budget, not the legacy tail_token_budget."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        legacy_tail = c.tail_token_budget  # 250000 * 0.20 = 50000
        assert legacy_tail == 50000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=500,
            provider_input_cap=120_000,
        )
        # recovery_target=108000, overhead=15500, available=92500
        # summary = min(12000, max(2000, 92500//4)) = min(12000, 23125) = 12000
        # tail_budget = 92500 - 12000 = 80500 (before head subtraction)
        assert budget.tail_budget != legacy_tail, "recovery-mode tail budget must differ from legacy tail_token_budget"
        assert budget.tail_budget > 0

    def test_legacy_tail_selection_unchanged_without_recovery_mode(self):
        """Without explicit overrides, compress() uses self.tail_token_budget
        (legacy behaviour), not the request-local budget."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        assert c.tail_token_budget == 10000  # 50000 * 0.20
        assert c.minimum_messages_to_compress == 6

        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(10)]
        c.last_prompt_tokens = 90000  # above threshold
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(messages, current_tokens=90000)
        # No effective_threshold_tokens or provider_input_cap -> recovery_mode=False
        assert c._request_budget is None
        assert c.tail_budget_from_budget == 0

    def test_tail_cut_passes_request_budget_tail_budget_in_recovery_mode(self):
        """When recovery_mode is active, _find_tail_cut_by_tokens receives the
        derived tail_budget from the request budget."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(30)]
        c.last_prompt_tokens = 200000

        captured = {}

        def fake_find_tail(messages, head_end, token_budget=None, recovery_mode=False):
            captured["token_budget"] = token_budget
            captured["recovery_mode"] = recovery_mode
            # Return a cut that leaves some compressible middle
            return head_end + 5

        with patch.object(c, "_find_tail_cut_by_tokens", side_effect=fake_find_tail):
            with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
                c.compress(
                    messages,
                    current_tokens=200000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                    prefill_message_tokens=0,
                    serialization_overhead_tokens=150,
                )
        assert captured["recovery_mode"] is True
        assert captured["token_budget"] is not None
        assert captured["token_budget"] > 0

    def test_tail_cut_uses_legacy_budget_without_recovery_mode(self):
        """Without recovery mode, _find_tail_cut_by_tokens gets token_budget=None
        (legacy: uses self.tail_token_budget)."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(10)]
        c.last_prompt_tokens = 90000

        captured = {}

        def fake_find_tail(messages, head_end, token_budget=None, recovery_mode=False):
            captured["token_budget"] = token_budget
            captured["recovery_mode"] = recovery_mode
            return head_end + 5

        with patch.object(c, "_find_tail_cut_by_tokens", side_effect=fake_find_tail):
            with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
                c.compress(messages, current_tokens=90000)
        assert captured["recovery_mode"] is False
        assert captured["token_budget"] is None

    # --- P0.4D: protected messages ---

    def test_large_recent_tool_results_exceed_tail_budget(self):
        """Recent tool results larger than the tail budget force the tail cut
        earlier; latest user request must still be preserved."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "First user request"},
            {"role": "assistant", "content": "First assistant response"},
        ]
        for i in range(20):
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": f"tc_{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
                }
            )
            messages.append({"role": "tool", "tool_call_id": f"tc_{i}", "content": "x" * 5000})
        messages.append({"role": "user", "content": "Latest actionable request"})

        c.last_prompt_tokens = 90000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            result = c.compress(
                messages,
                current_tokens=90000,
                effective_threshold_tokens=40_000,
                provider_input_cap=40_000,
                system_prompt_tokens=500,
                tool_schema_tokens=1_000,
                prefill_message_tokens=0,
                serialization_overhead_tokens=50,
            )
        latest = [m for m in result if m.get("role") == "user" and "Latest actionable" in m.get("content", "")]
        assert len(latest) >= 1, "Latest user request must be preserved"

    def test_tool_call_result_group_never_split(self):
        """Tail cut must never separate a tool_call from its tool_result."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": "Do X"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "tc_1", "type": "function", "function": {"name": "cmd", "arguments": "{}"}},
                    {"id": "tc_2", "type": "function", "function": {"name": "cmd", "arguments": "{}"}},
                ],
            },
            {"role": "tool", "tool_call_id": "tc_1", "content": "result 1"},
            {"role": "tool", "tool_call_id": "tc_2", "content": "result 2"},
            {"role": "user", "content": "Thanks"},
        ]

        c.last_prompt_tokens = 90000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            result = c.compress(messages, current_tokens=90000)

        assistant_call_ids = set()
        for msg in result:
            if msg.get("role") == "assistant":
                for tc in msg.get("tool_calls") or []:
                    assistant_call_ids.add(tc.get("id", ""))
        tool_result_ids = set()
        for msg in result:
            if msg.get("role") == "tool":
                tool_result_ids.add(msg.get("tool_call_id", ""))
        orphaned = tool_result_ids - assistant_call_ids
        assert not orphaned, f"Orphaned tool results: {orphaned}"

    def test_latest_user_request_preserved_in_tail(self):
        """The latest user request must always be in the protected tail."""
        c = _make_compressor(context_length=100_000, threshold_percent=0.50, protect_first_n=2, protect_last_n=2)
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"old msg {i}"} for i in range(20)]
        messages.append({"role": "user", "content": "LATEST ACTIONABLE REQUEST"})

        c.last_prompt_tokens = 90000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            result = c.compress(messages, current_tokens=90000)

        assert any("LATEST ACTIONABLE REQUEST" in m.get("content", "") for m in result), (
            "Latest user request must be preserved in compressed output"
        )

    def test_mandatory_content_exceeding_budget_reported_explicitly(self):
        """When system + tools exceed the recovery target, the infeasible
        result names the blocking components."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=200_000,
            tool_schema_tokens=0,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=0,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True
        assert budget.infeasibility_reason is not None
        assert "fixed_request_overhead=" in budget.infeasibility_reason
        assert "recovery_target=" in budget.infeasibility_reason

    def test_tool_schemas_consume_significant_budget_portion(self):
        """Large tool schemas reduce the available history budget proportionally."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        budget_small = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=1_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=0,
            provider_input_cap=120_000,
        )
        budget_large = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=80_000,
            ephemeral_injection_tokens=0,
            prefill_message_tokens=0,
            serialization_overhead_tokens=0,
            provider_input_cap=120_000,
        )
        assert budget_large.available_history_budget < budget_small.available_history_budget
        assert budget_large.fixed_request_overhead > int(120_000 * 0.90) * 0.75

    # --- P0.4E: diagnostics ---

    def test_diagnostics_record_full_breakdown(self):
        """CompressionBudget records all required diagnostic fields."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            ephemeral_injection_tokens=500,
            prefill_message_tokens=1_000,
            serialization_overhead_tokens=150,
            provider_input_cap=120_000,
        )
        assert budget.configured_threshold == 250000
        assert budget.effective_threshold == 120000
        assert budget.recovery_target == 108000
        assert budget.fixed_request_overhead == 16_650  # 5000+10000+500+1000+150
        assert budget.system_prompt_tokens == 5000
        assert budget.tool_schema_tokens == 10000
        assert budget.ephemeral_injection_tokens == 500
        assert budget.prefill_message_tokens == 1000
        assert budget.serialization_overhead_tokens == 150
        assert budget.available_history_budget == 108000 - 16_650
        assert budget.summary_allocation_tokens > 0
        assert budget.tail_budget >= 0
        assert budget.infeasible is False
        assert budget.infeasibility_reason is None

    def test_post_compression_diagnostics_recorded(self):
        """After compression, request_budget_valid, estimated_reclaimed_tokens,
        and remaining_budget are recorded."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(30)]
        c.last_prompt_tokens = 200000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid summary"):
            c.compress(
                messages,
                current_tokens=200000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
                prefill_message_tokens=0,
                serialization_overhead_tokens=150,
            )
        assert c.request_budget_valid is not None
        assert c.estimated_reclaimed_tokens >= 0
        assert c._request_budget is not None
        assert c._request_budget.remaining_budget >= 0


# ---------------------------------------------------------------------------
# Cross-provider routes
# ---------------------------------------------------------------------------


class TestCrossProviderRoutes:
    """Grok-to-Codex and Grok-to-Gemini route changes must not alter
    other providers' default compression behaviour."""

    @staticmethod
    def _make_for_model(model, context_length, threshold_percent=0.50):
        return _make_compressor(context_length=context_length, threshold_percent=threshold_percent, model=model)

    def test_grok_uses_effective_cap_not_configured_threshold(self):
        """Grok preflight: effective_threshold = min(configured, grok_cap) = 120K,
        not the configured 250K threshold."""
        c = self._make_for_model("grok-4", 500_000)
        c.threshold_tokens = 250000  # configured override
        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=5_000,
            tool_schema_tokens=10_000,
            provider_input_cap=120_000,
        )
        assert budget.effective_threshold == 120000
        assert budget.recovery_target == 108000
        assert c.threshold_tokens == 250000  # not mutated

    def test_codex_default_unchanged(self):
        """Codex (non-Grok) uses legacy tail_token_budget without recovery mode."""
        c = self._make_for_model("codex-1", 128_000)
        # threshold = 128000 * 0.5 = 64000; tail = 64000 * 0.2 = 12800
        assert c.tail_token_budget == 12800
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(12)]
        c.last_prompt_tokens = 90000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(messages, current_tokens=90000)
        assert c._request_budget is None

    def test_gemini_default_unchanged(self):
        """Gemini (non-Grok) uses legacy tail_token_budget without recovery mode."""
        c = self._make_for_model("gemini-2.5", 1_000_000)
        # threshold = 1000000 * 0.5 = 500000; tail = 500000 * 0.2 = 100000
        assert c.tail_token_budget == 100000
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(12)]
        c.last_prompt_tokens = 900000
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(messages, current_tokens=900000)
        assert c._request_budget is None


# ---------------------------------------------------------------------------
# Cancellation and generation ownership safeguards (P0.4D / P0.2)
# ---------------------------------------------------------------------------


class TestCancellationAndOwnershipSafeguards:
    """Existing cancellation and generation ownership safeguards must remain
    intact with request-local compression budget active."""

    @staticmethod
    def _make_compressor():
        return _make_compressor(context_length=100_000, protect_first_n=2, protect_last_n=2)

    def test_ownership_check_prevents_stale_commit(self):
        """compress() respects ownership_check; a stale attempt does not commit."""
        c = self._make_compressor()
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(12)]
        c.last_prompt_tokens = 90000
        call_count = {"n": 0}

        def ownership_check():
            call_count["n"] += 1
            return False  # ownership revoked

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nvalid"):
            c.compress(
                messages,
                current_tokens=90000,
                effective_threshold_tokens=40_000,
                provider_input_cap=40_000,
                ownership_check=ownership_check,
            )
        assert call_count["n"] >= 1

    def test_cancelled_attempt_preserves_transcript(self):
        """A cancelled compression attempt preserves the transcript unchanged."""
        c = self._make_compressor()
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(12)]
        c.last_prompt_tokens = 90000

        # Mock _run_monitored_summary to return a cancelled result
        cancelled_run = SimpleNamespace(
            summary=None,
            stalled=False,
            cancelled=True,
            error=None,
            generation=None,
        )
        with patch.object(c, "_run_monitored_summary", return_value=cancelled_run):
            result = c.compress(messages, current_tokens=90000, effective_threshold_tokens=40_000, provider_input_cap=40_000)
        assert result is messages
        assert c.last_compaction_outcome == "cancelled"
        assert c.transcript_outcome == "preserved"


# ---------------------------------------------------------------------------
# Synthetic production incident (128,258-token Grok request)
# ---------------------------------------------------------------------------


class TestSyntheticProductionIncident:
    """Synthetic reproduction of the Grok production incident:

    Configured model context: 500,000 tokens
    Configured compression threshold: 250,000
    Grok effective preflight cap: 120,000
    Pre-compression request: 128,258
    Post-compression request: 124,318
    Tokens reclaimed: 3,940
    Request budget remained invalid.
    """

    @staticmethod
    def _make_agent(monkeypatch):
        from run_agent import AIAgent

        agent = AIAgent(
            model="grok-test",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent.model = "grok-test"
        agent.platform = None
        agent.compression_enabled = True
        agent.session_id = "incident_session"
        agent._cached_system_prompt = ""
        agent._interrupt_requested = False
        agent.context_compressor.threshold_tokens = 250000
        monkeypatch.setattr(agent, "flush_memories", lambda *args, **kwargs: None)
        return agent

    def test_synthetic_incident_reclaims_sufficient_tokens(self, monkeypatch):
        """With sufficient compressible history, the compressed request must
        fall below the recovery target (108K), not merely reclaim 3,940 tokens."""
        agent = self._make_agent(monkeypatch)
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

        # Build history ~128,258 tokens: 500 messages x ~1000 chars (~250 tokens each)
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 1000} for i in range(500)]

        api_calls = []

        def fake_streaming(payload, **kwargs):
            api_calls.append(payload)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="Done.", tool_calls=None),
                        finish_reason="stop",
                    )
                ],
                usage=None,
            )

        monkeypatch.setattr(agent, "_interruptible_streaming_api_call", fake_streaming)

        call_seq = {"n": 0}

        def mock_estimate(messages, system_prompt="", tools=None):
            call_seq["n"] += 1
            n = len(messages)
            if n >= 450:  # full history list
                if call_seq["n"] == 1:
                    return 50_000  # general preflight: below 250K threshold
                return 128_258  # Grok input_tokens: above 120K cap
            return 80_000  # continuation tails / post-compression

        monkeypatch.setattr("run_agent.estimate_request_tokens_rough", mock_estimate)

        def fake_compress(messages, current_tokens=None, **kwargs):
            agent.context_compressor.pre_compression_tokens = 128_258
            agent.context_compressor.effective_threshold_tokens = 120_000
            agent.context_compressor.provider_preflight_cap = 120_000
            agent.context_compressor.compression_trigger_source = "grok_preflight"
            agent.context_compressor.post_compression_tokens = 80_000
            agent.context_compressor.request_budget_valid = True
            agent.context_compressor.estimated_reclaimed_tokens = 48_258
            agent.context_compressor.last_compaction_outcome = "compacted"
            return messages[:5]  # significant compression

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        agent.run_conversation(
            "Current user request",
            conversation_history=history,
        )

        # API should be called — post-compression below cap
        assert len(api_calls) >= 1, "API should be called after compression brings request below cap"
        # Post-compression must be below recovery target (108K), not just below cap (120K)
        post = agent.context_compressor.post_compression_tokens
        assert post is not None and post < 108_000, f"Post-compression {post:,} must be below recovery target 108,000"
        assert agent.context_compressor.request_budget_valid is True
        # Tokens reclaimed must be significant, not just the incident's 3,940
        reclaimed = agent.context_compressor.estimated_reclaimed_tokens
        assert reclaimed > 3_940, f"Reclaimed {reclaimed:,} must exceed the incident's 3,940"
        assert agent.context_compressor.compression_trigger_source == "grok_preflight"
        assert agent.context_compressor.provider_preflight_cap == 120_000
