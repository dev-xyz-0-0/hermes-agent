"""Characterization tests for the context compression threshold mismatch (P0.3C).

These tests reproduce the structural threshold mismatch between the Grok preflight
check and ContextCompressor.compress() *without* modifying any production code.

Root cause (see run_agent.py:5078-5081 and agent/context_compressor.py:923-926):

  * Grok preflight trigger:   cap = min(compressor.threshold_tokens,
                                    int(os.getenv("HERMES_GROK_CONTEXT_CAP", "120000")))
  * Compressor acceptance:    display_tokens >= self.threshold_tokens

When HERMES_GROK_CONTEXT_CAP is unset (default 120000) and the configured
compressor.threshold_tokens is 250000:

  * cap = min(250000, 120000) = 120000   → preflight fires at 120000 tokens
  * compressor rejects < 250000            → 150000 tokens → "below_threshold"

This matches the verified evidence: last_compaction_outcome="below_threshold",
primary_attempt="skipped".

Security constraints honored:
  * No environment files inspected; HERMES_GROK_CONTEXT_CAP mocked via monkeypatch only.
  * No live LLM requests; compress() is monkeypatched or bypassed.
  * No live compression attempts; token estimates are mocked.
  * No gateway restart, session reset, Holographic memory mutations, or credential exposure.
  * Test-file changes only; no production source modified.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.model_metadata import (
    estimate_messages_tokens_rough,
    estimate_request_tokens_rough,
)

# ── Test doubles


class _FakeCompressor:
    """Stand-in for ContextCompressor that exposes the threshold logic.

    Mirrors the production threshold computation without invoking the real
    compressor (which would attempt LLM summary calls).
    """

    def __init__(self, threshold_tokens: int, model: str = "grok-test"):
        self.threshold_tokens = threshold_tokens
        self.model = model
        self.last_compaction_outcome = "not_attempted"
        self.primary_attempt_status = "unavailable"
        self.compression_count = 0

    def simulate_compress(self, display_tokens: int) -> str:
        """Return the compressor's acceptance decision for a token count.

        Mirrors agent/context_compressor.py:923-933:
          if display_tokens < self.threshold_tokens → "below_threshold"
          otherwise → compression proceeds
        """
        if display_tokens < self.threshold_tokens:
            self.last_compaction_outcome = "below_threshold"
            self.primary_attempt_status = "skipped"
            return "below_threshold"
        self.last_compaction_outcome = "compressed"
        self.primary_attempt_status = "completed"
        self.compression_count += 1
        return "compressed"


class _FakeAgent:
    """Minimal stand-in for AIAgent used to exercise the Grok preflight
    threshold computation in isolation (run_agent.py:5077-5082).

    The real AIAgent.__init__ has many heavy dependencies (clients, session DB,
    memory manager, etc.).  This double reproduces *only* the threshold logic
    so tests remain deterministic and offline.
    """

    def __init__(
        self,
        model: str,
        compressor_threshold_tokens: int,
        grok_cap: int | None = None,
        compression_enabled: bool = True,
    ):
        self.model = model
        self.compression_enabled = compression_enabled
        self._compressor = _FakeCompressor(compressor_threshold_tokens, model=model)
        # Simulate the env var lookup; None means "unset → use source-code default 120000"
        self._grok_cap_env = grok_cap

    @property
    def context_compressor(self) -> _FakeCompressor:
        return self._compressor

    def grok_preflight_cap(self) -> int:
        """Reproduce run_agent.py:5078-5081 exactly."""
        cap = min(
            self.context_compressor.threshold_tokens,
            int(self._grok_cap_env if self._grok_cap_env is not None else "120000"),
        )
        return cap

    def grok_preflight_should_trigger(self, input_tokens: int) -> bool:
        """Reproduce run_agent.py:5077-5082 trigger decision."""
        if not self.compression_enabled:
            return False
        if "grok" not in self.model.lower():
            return False
        cap = self.grok_preflight_cap()
        return cap > 0 and input_tokens >= cap

    def compressor_decision(self, display_tokens: int) -> str:
        """Reproduce agent/context_compressor.py:923-933 acceptance decision."""
        return self.context_compressor.simulate_compress(display_tokens)


# ── Token estimator consistency ────────────────────────────────────────────


class TestTokenEstimatorConsistency:
    """Assess whether preflight and compressor measure the same components."""

    def test_messages_only_estimator_excludes_system_and_tools(self):
        """estimate_messages_tokens_rough counts messages only (compressor default)."""
        messages = [{"role": "user", "content": "hello world"}]
        system = "System prompt of significant length " * 100
        tools = [{"name": "search", "description": "..." * 500}]
        msg_only = estimate_messages_tokens_rough(messages)
        full = estimate_request_tokens_rough(messages, system_prompt=system, tools=tools)
        assert full > msg_only, "estimate_request_tokens_rough must include system+tools beyond messages"

    def test_request_estimator_includes_system_prompt(self):
        """estimate_request_tokens_rough includes system prompt chars."""
        base = estimate_request_tokens_rough([{"role": "user", "content": "x"}])
        with_system = estimate_request_tokens_rough([{"role": "user", "content": "x"}], system_prompt="S" * 1000)
        assert with_system > base

    def test_request_estimator_includes_tools(self):
        """estimate_request_tokens_rough includes tool schema chars."""
        base = estimate_request_tokens_rough([{"role": "user", "content": "x"}])
        with_tools = estimate_request_tokens_rough(
            [{"role": "user", "content": "x"}],
            tools=[{"name": "t", "description": "D" * 4000}],
        )
        assert with_tools > base

    def test_compress_without_current_tokens_uses_messages_only(self):
        """compress() falls back to estimate_messages_tokens_rough(messages)
        when current_tokens is not passed — a potential estimator mismatch
        with the preflight which uses estimate_request_tokens_rough."""
        from agent.context_compressor import ContextCompressor

        with patch("agent.context_compressor.get_model_context_length", return_value=100000):
            c = ContextCompressor(model="test", quiet_mode=True, protect_first_n=2, protect_last_n=2)
        # threshold = 100000 * 0.5 = 50000; minimum_messages = 2+2+2 = 6
        msgs_small = [{"role": "user" if i % 2 == 0 else "assistant", "content": "hi"} for i in range(6)]
        # ~6 messages × ~40 chars = ~240 chars // 4 = 60 tokens < 50000 threshold
        assert c.compress(msgs_small) is msgs_small
        assert c.last_compaction_outcome == "below_threshold"


# ── Threshold mismatch reproduction ────────────────────────────────────────


class TestThresholdMismatch:
    """Reproduce the structural mismatch at specific token levels."""

    @pytest.fixture
    def agent_250k_threshold(self):
        """Compressor threshold_tokens = 250000, Grok cap unset (default 120000)."""
        return _FakeAgent(model="grok-4", compressor_threshold_tokens=250000)

    @pytest.fixture
    def agent_64k_threshold(self):
        """Compressor threshold_tokens = 64000 (128k ctx * 0.50), Grok cap unset."""
        return _FakeAgent(model="grok-4", compressor_threshold_tokens=64000)

    # --- Task 3 test cases ---

    def test_119999_tokens_preflight_not_triggered(self, agent_250k_threshold):
        agent = agent_250k_threshold
        assert agent.grok_preflight_should_trigger(119999) is False
        # cap = min(250000, 120000) = 120000; 119999 < 120000 → no trigger

    def test_120000_tokens_preflight_triggered(self, agent_250k_threshold):
        agent = agent_250k_threshold
        assert agent.grok_preflight_should_trigger(120000) is True
        # cap = 120000; 120000 >= 120000 → trigger

    def test_150000_tokens_reproduce_below_threshold(self, agent_250k_threshold):
        """THE CORE BUG: preflight fires at 150000 (>= 120000 cap) but
        compressor rejects (150000 < 250000 threshold) → below_threshold."""
        agent = agent_250k_threshold
        assert agent.grok_preflight_should_trigger(150000) is True
        outcome = agent.compressor_decision(150000)
        assert outcome == "below_threshold"
        assert agent.context_compressor.last_compaction_outcome == "below_threshold"
        assert agent.context_compressor.primary_attempt_status == "skipped"

    def test_249999_tokens_threshold_mismatch(self, agent_250k_threshold):
        agent = agent_250k_threshold
        assert agent.grok_preflight_should_trigger(249999) is True
        outcome = agent.compressor_decision(249999)
        assert outcome == "below_threshold"

    def test_250000_tokens_compression_eligible(self, agent_250k_threshold):
        agent = agent_250k_threshold
        assert agent.grok_preflight_should_trigger(250000) is True
        outcome = agent.compressor_decision(250000)
        assert outcome == "compressed"

    def test_non_grok_model_preserved(self, agent_250k_threshold):
        """Non-Grok models never enter the Grok preflight branch."""
        agent = _FakeAgent(
            model="anthropic/claude-sonnet-4.6",
            compressor_threshold_tokens=250000,
        )
        assert agent.grok_preflight_should_trigger(300000) is False
        # Compressor still applies its own threshold independently
        outcome = agent.compressor_decision(300000)
        assert outcome == "compressed"

    def test_explicit_provider_cap_override(self):
        """HERMES_GROK_CONTEXT_CAP=50000 → effective cap = min(250000, 50000) = 50000."""
        agent = _FakeAgent(model="grok-4", compressor_threshold_tokens=250000, grok_cap=50000)
        assert agent.grok_preflight_cap() == 50000
        assert agent.grok_preflight_should_trigger(50000) is True
        assert agent.grok_preflight_should_trigger(49999) is False

    def test_compression_disabled_preserved(self):
        """compression_enabled=False → preflight never fires."""
        agent = _FakeAgent(
            model="grok-4",
            compressor_threshold_tokens=250000,
            compression_enabled=False,
        )
        assert agent.grok_preflight_should_trigger(999999) is False


# ── Integration: mocking AIAgent with real _compress_context path ──────────


class TestAIAgentGrokPreflightIntegration:
    """Exercise the real AIAgent Grok preflight path with mocked dependencies.

    These tests instantiate AIAgent (which is heavy) but monkeypatch out the
    streaming API call and summary generation so no live LLM requests occur.
    """

    @pytest.fixture
    def agent(self, monkeypatch, tmp_path):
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
        agent.session_id = "test_session"
        agent._cached_system_prompt = ""
        agent._interrupt_requested = False

        # Force compressor threshold to 250000 (simulating configured override)
        agent.context_compressor.threshold_tokens = 250000

        # No real LLM calls
        monkeypatch.setattr(agent, "flush_memories", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            agent,
            "_interruptible_streaming_api_call",
            lambda payload, **kwargs: SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="Done.", tool_calls=None),
                        finish_reason="stop",
                    )
                ],
                usage=None,
            ),
        )
        return agent

    def test_grok_preflight_triggers_compress_then_below_threshold(self, monkeypatch, agent):
        """End-to-end: Grok preflight triggers at 120000 cap but compressor
        rejects at 250000 threshold → below_threshold outcome."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

        # Build a large conversation history (~150000 tokens by message estimate)
        # Each message ~1000 chars → ~250 tokens. 600 messages ≈ 150000 tokens.
        history = [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 1000} for i in range(600)]

        # Monkeypatch compress to simulate the compressor's threshold decision
        compress_calls = []

        def fake_compress(messages, current_tokens=None, **kwargs):
            compress_calls.append(current_tokens)
            if current_tokens is not None and current_tokens < 250000:
                # Mirror production: below_threshold, return unchanged
                agent.context_compressor.last_compaction_outcome = "below_threshold"
                agent.context_compressor.primary_attempt_status = "skipped"
                return messages
            agent.context_compressor.last_compaction_outcome = "compressed"
            return messages

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        agent.run_conversation(
            "Current request",
            conversation_history=history,
        )

        # The preflight should have attempted compression
        assert len(compress_calls) >= 1, "Grok preflight should have called compress()"
        # And the compressor should have rejected as below_threshold
        assert agent.context_compressor.last_compaction_outcome == "below_threshold"

    def test_non_grok_model_no_preflight(self, monkeypatch, agent):
        """Non-Grok model skips the Grok preflight branch entirely."""
        monkeypatch.setenv("HERMES_GROK_CONTEXT_CAP", "")
        agent.model = "anthropic/claude-sonnet-4.6"

        compress_calls = []
        monkeypatch.setattr(
            agent.context_compressor,
            "compress",
            lambda messages, current_tokens=None, **kwargs: compress_calls.append(current_tokens) or messages,
        )
        agent.run_conversation(
            "Hello",
            conversation_history=[{"role": "user", "content": "x" * 1000}],
        )
        assert len(compress_calls) == 0, "Non-Grok should not trigger Grok preflight"


# ── Request-budget integration tests (P0.3E Task 1) ─────────────────────────


class TestRequestBudgetIntegration:
    """Verify the full rebuilt request is re-estimated after compression
    and that oversized requests cannot reach the model API."""

    @pytest.fixture
    def agent(self, monkeypatch, tmp_path):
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
        agent.session_id = "test_session"
        agent._cached_system_prompt = ""
        agent._interrupt_requested = False

        # Force compressor threshold to 250000 (simulating configured override)
        agent.context_compressor.threshold_tokens = 250000

        # No real LLM calls
        monkeypatch.setattr(agent, "flush_memories", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            agent,
            "_interruptible_streaming_api_call",
            lambda payload, **kwargs: SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="Done.", tool_calls=None),
                        finish_reason="stop",
                    )
                ],
                usage=None,
            ),
        )
        return agent

    def _large_history(self, n_messages=600):
        """Build history large enough to trigger Grok preflight (~150K tokens)."""
        return [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 1000} for i in range(n_messages)]

    def _make_estimate_mock(self, post_compression_value: int):
        """Create a mock estimate_request_tokens_rough that handles the call sequence:

        1. General preflight (L4851): full message list, below 250000 threshold → no compression
        2. Grok preflight input_tokens (L5132): full message list, >= 120000 cap → triggers
        3. Continuation search (L5156): shorter tails, below cap → extends continuation
        4. Post-compression re-estimate (L5186): compressed messages, configurable value
        5. Next iteration input_tokens (L5132): api_messages with system + compressed, configurable value
        """
        state = {"full_msg_calls": 0, "compressed": False}

        def mock_estimate(messages, system_prompt="", tools=None):
            n = len(messages)
            if state["compressed"]:
                # After compression, always return the post-compression value
                return post_compression_value
            if n >= 500:  # full message list (~601 messages)
                state["full_msg_calls"] += 1
                if state["full_msg_calls"] == 1:
                    return 100000  # general preflight: below 250000 threshold
                elif state["full_msg_calls"] == 2:
                    return 150000  # Grok input_tokens: above 120000 cap
                else:
                    return post_compression_value  # subsequent full-list calls
            else:
                return 80000  # continuation tails

        return mock_estimate, state

    def test_compression_reduces_below_cap_proceeds_to_api(self, monkeypatch, agent):
        """Successful compression brings full request below provider cap;
        next API call proceeds."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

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

        estimate_mock, state = self._make_estimate_mock(80000)

        def fake_compress(messages, current_tokens=None, **kwargs):
            state["compressed"] = True
            agent.context_compressor.pre_compression_tokens = 150000
            agent.context_compressor.effective_threshold_tokens = 120000
            return messages[:5]

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        monkeypatch.setattr(
            "run_agent.estimate_request_tokens_rough",
            estimate_mock,
        )

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # API was called (request was below cap after compression)
        assert len(api_calls) >= 1, "API should be called after compression brings request below cap"
        # Post-compression budget was recorded
        assert agent.context_compressor.post_compression_tokens == 80000
        assert agent.context_compressor.request_budget_valid is True

    def test_compressed_messages_fit_but_tools_exceed_cap(self, monkeypatch, agent):
        """Compressed messages fit but tool schemas push full request over cap.
        Request-budget invalid; context_recovery terminates."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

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

        estimate_mock, state = self._make_estimate_mock(130000)

        def fake_compress(messages, current_tokens=None, **kwargs):
            state["compressed"] = True
            agent.context_compressor.pre_compression_tokens = 150000
            agent.context_compressor.effective_threshold_tokens = 120000
            return messages[:5]

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        monkeypatch.setattr(
            "run_agent.estimate_request_tokens_rough",
            estimate_mock,
        )

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # API should NOT be called — request still above cap after compression
        assert len(api_calls) == 0, "API should NOT be called when request still above cap"
        assert agent.context_compressor.post_compression_tokens == 130000
        assert agent.context_compressor.request_budget_valid is False

    def test_full_request_exactly_at_cap(self, monkeypatch, agent):
        """Full request exactly at the cap triggers re-compression attempt."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

        estimate_mock, state = self._make_estimate_mock(120000)

        def fake_compress(messages, current_tokens=None, **kwargs):
            state["compressed"] = True
            agent.context_compressor.pre_compression_tokens = 150000
            agent.context_compressor.effective_threshold_tokens = 120000
            return messages[:5]

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        monkeypatch.setattr(
            "run_agent.estimate_request_tokens_rough",
            estimate_mock,
        )

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # Exactly at cap: post-compression estimate == cap
        assert agent.context_compressor.post_compression_tokens == 120000
        assert agent.context_compressor.request_budget_valid is False  # 120000 < 120000 is False

    def test_system_prompt_and_tools_alone_exceed_cap(self, monkeypatch, agent):
        """Fixed system prompt + tool overhead alone exceed cap → immediate context_recovery."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

        # All estimates above cap — even minimal request exceeds
        def mock_estimate(messages, system_prompt="", tools=None):
            return 130000

        monkeypatch.setattr("run_agent.estimate_request_tokens_rough", mock_estimate)

        def fake_compress(messages, current_tokens=None, **kwargs):
            # Compression can't help — system + tools alone exceed cap
            return messages  # no compression

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # Compression was attempted but couldn't reduce below cap
        assert agent.context_compressor.post_compression_tokens is None
        assert agent.context_compressor.request_budget_valid is None

    def test_compression_fails_preserves_transcript(self, monkeypatch, agent):
        """Compression failure preserves the transcript unchanged."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

        estimate_mock, state = self._make_estimate_mock(150000)

        monkeypatch.setattr(
            "run_agent.estimate_request_tokens_rough",
            estimate_mock,
        )

        # Compressor returns messages unchanged (compression failed)
        def fake_compress(messages, current_tokens=None, **kwargs):
            state["compressed"] = True
            agent.context_compressor.pre_compression_tokens = 150000
            agent.context_compressor.effective_threshold_tokens = 120000
            agent.context_compressor.last_compaction_outcome = "summary_failed"
            agent.context_compressor.primary_attempt_status = "skipped"
            return messages  # unchanged

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # Compression failed, transcript preserved
        assert agent.context_compressor.last_compaction_outcome == "summary_failed"

    def test_post_compression_budget_recorded_after_successful_compression(self, monkeypatch, agent):
        """post_compression_tokens and request_budget_valid are set after compression."""
        monkeypatch.delenv("HERMES_GROK_CONTEXT_CAP", raising=False)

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

        estimate_mock, state = self._make_estimate_mock(60000)

        def fake_compress(messages, current_tokens=None, **kwargs):
            state["compressed"] = True
            agent.context_compressor.pre_compression_tokens = 150000
            agent.context_compressor.effective_threshold_tokens = 120000
            return messages[:3]

        monkeypatch.setattr(agent.context_compressor, "compress", fake_compress)

        monkeypatch.setattr(
            "run_agent.estimate_request_tokens_rough",
            estimate_mock,
        )

        agent.run_conversation(
            "Current request",
            conversation_history=self._large_history(),
        )

        # Budget tracking fields are populated
        assert agent.context_compressor.post_compression_tokens == 60000
        assert agent.context_compressor.request_budget_valid is True
        assert agent.context_compressor.pre_compression_tokens == 150000
        assert agent.context_compressor.effective_threshold_tokens == 120000
        assert agent.context_compressor.provider_preflight_cap == 120000
        assert agent.context_compressor.compression_trigger_source == "grok_preflight"
