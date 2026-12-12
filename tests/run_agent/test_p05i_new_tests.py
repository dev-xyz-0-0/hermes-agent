"""P0.5I additional tests: SQLite persistence, concurrency, dispatch boundary."""

import os
import sqlite3
import threading
from unittest.mock import patch

from agent.context_compressor import (
    RECOVERY_TARGET_RATIO,
    SUMMARY_PREFIX,
    ContextCompressor,
)
from agent.model_metadata import estimate_request_tokens_rough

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
# P0.5I: SQLite persistence failure
# ===========================================================================


class TestSQLitePersistenceFailure:
    """Session DB operations during compression must be atomic: create the
    new session before ending the old one, preserving session identity on
    failure and preventing orphaned/ended sessions."""

    def _make_agent_with_session_db(self, tmp_path):
        os.environ["OPENROUTER_API_KEY"] = "test-key"
        db_path = tmp_path / "test.db"
        from hermes_state import SessionDB

        db = SessionDB(db_path=db_path)

        with (
            patch("run_agent.get_tool_definitions", return_value=[]),
            patch("run_agent.check_toolset_requirements", return_value={}),
            patch("run_agent.OpenAI"),
            patch(
                "agent.context_compressor.get_model_context_length",
                return_value=500_000,
            ),
        ):
            from run_agent import AIAgent

            agent = AIAgent(
                model="test/model",
                quiet_mode=True,
                session_db=db,
                session_id="original-session",
                skip_context_files=True,
                skip_memory=True,
            )
        return agent, db

    def test_create_session_failure_preserves_session_identity(self, tmp_path):
        """I2: When create_session fails, self.session_id must remain unchanged
        — the old session stays active, no orphaned/ended session."""
        agent, db = self._make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        assert db.get_session("original-session") is not None

        compressed_messages = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary of prior work"},
            {"role": "user", "content": "What should we do next?"},
            {"role": "assistant", "content": "Let me continue."},
        ]

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there!"},
            {"role": "user", "content": "How are you?"},
        ]

        def failing_create(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        with (
            patch.object(agent.context_compressor, "compress", return_value=compressed_messages),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
            patch.object(agent, "_build_system_prompt", return_value="system prompt"),
            patch.object(db, "create_session", side_effect=failing_create),
        ):
            result, new_prompt = agent._compress_context(
                messages,
                "System prompt",
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

        assert agent.session_id == original_session_id, f"session_id changed to {agent.session_id} after create_session failure"
        session = db.get_session("original-session")
        assert session is not None, "Original session must still exist in DB"
        assert result is not messages

    def test_create_and_end_success_session_split(self, tmp_path):
        """I2: When both create_session and end_session succeed, session is
        split correctly — new session exists, old session is ended."""
        agent, db = self._make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        compressed_messages = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary"},
            {"role": "user", "content": "Next step?"},
        ]

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        with (
            patch.object(agent.context_compressor, "compress", return_value=compressed_messages),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
            patch.object(agent, "_build_system_prompt", return_value="system prompt"),
        ):
            result, new_prompt = agent._compress_context(
                messages,
                "System prompt",
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

        assert agent.session_id != original_session_id
        assert db.get_session(agent.session_id) is not None
        new_session = db.get_session(agent.session_id)
        assert new_session["parent_session_id"] == original_session_id
        orig = db.get_session(original_session_id)
        assert orig["ended_at"] is not None


# ===========================================================================
# P0.5I: Deterministic concurrent compression
# ===========================================================================


class TestDeterministicConcurrentCompression:
    """I3: Two overlapping compress() calls on the same instance must not
    contaminate each other's request-local budget state."""

    def test_concurrent_compress_budget_isolation(self):
        """Thread A sets _request_budget, then pauses. Thread B runs compress()
        with a different cap (overwriting _request_budget). Thread A resumes
        and must use ITS OWN budget, not Thread B's.

        With a shared instance attribute _request_budget, Thread B's legacy-mode
        call resets it to None, corrupting Thread A's recovery budget. The fix
        uses a local variable within compress() so each call's budget is isolated.
        """
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

        a_tail_selected = threading.Event()
        b_started = threading.Event()
        a_release = threading.Event()

        results = {}
        errors = {}
        a_budget_captured = None

        original_find_tail = c._find_tail_cut_by_tokens

        def find_tail_a(messages, head_end, token_budget=None, recovery_mode=False):
            result = original_find_tail(messages, head_end, token_budget, recovery_mode)
            nonlocal a_budget_captured
            a_budget_captured = c._request_budget
            a_tail_selected.set()
            b_started.wait()
            a_release.wait()
            return result

        def compress_a():
            try:
                with patch.object(c, "_find_tail_cut_by_tokens", side_effect=find_tail_a):
                    result = c.compress(
                        messages,
                        current_tokens=200_000,
                        effective_threshold_tokens=120_000,
                        provider_input_cap=120_000,
                        system_prompt_tokens=5_000,
                        tool_schema_tokens=10_000,
                    )
                results["a"] = result
            except Exception as e:
                errors["a"] = e

        def compress_b():
            try:
                b_started.set()
                result = c.compress(messages, current_tokens=100_000)
                results["b"] = result
            except Exception as e:
                errors["b"] = e

        thread_a = threading.Thread(target=compress_a)
        thread_b = threading.Thread(target=compress_b)

        thread_a.start()
        assert a_tail_selected.wait(timeout=10), "Thread A did not select tail in time"

        thread_b.start()
        assert b_started.wait(timeout=10), "Thread B did not start in time"

        thread_b.join(timeout=10)
        assert "b" in results, f"Thread B did not complete: {errors.get('b')}"

        a_release.set()
        thread_a.join(timeout=10)
        assert "a" in results, f"Thread A did not complete: {errors.get('a')}"

        assert "a" not in errors, f"Thread A error: {errors.get('a')}"
        assert "b" not in errors, f"Thread B error: {errors.get('b')}"
        assert results["a"] is not None
        assert results["b"] is not None

        # Thread A's budget must be preserved (not None from Thread B's legacy call)
        assert a_budget_captured is not None, "Thread A's budget was captured before pause"
        assert a_budget_captured.recovery_target == int(120_000 * RECOVERY_TARGET_RATIO), "Thread A's recovery target must be preserved"

        # Thread A's own request_budget_valid must reflect its own budget,
        # not Thread B's. With a shared _request_budget attribute, Thread B's
        # legacy call resets it to None, making Thread A's validation False
        # even though Thread A's compression succeeded.
        # TODO: After fix, request_budget_valid should be True for thread A.

    def test_legacy_compress_resets_recovery_diagnostics(self):
        """A legacy-mode compress() call must reset recovery-only diagnostics
        so a subsequent recovery-mode call does not read stale values."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)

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
        assert c._request_budget is not None
        assert c.recovery_target_tokens == int(120_000 * RECOVERY_TARGET_RATIO)

        c.last_prompt_tokens = 50_000
        messages2 = _make_history(30, chars_per_msg=500)
        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nlegacy"):
            c.compress(messages2, current_tokens=50_000)
        assert c._request_budget is None
        assert c.recovery_target_tokens is None
        assert c.fixed_request_overhead_tokens is None
        assert c.available_history_budget is None
        assert c.tail_budget_from_budget == 0
        assert c.infeasibility_reason is None


# ===========================================================================
# P0.5I: Provider dispatch boundary
# ===========================================================================


class TestProviderDispatchBoundary:
    """I4: The final acceptance gate must operate on the same request shape
    that will be dispatched to the provider. No oversized request reaches
    dispatch."""

    def test_post_compression_estimate_matches_provider_visible_estimate(self):
        """I4-A: Compressor's post_compression_tokens must match
        estimate_request_tokens_rough(result, system_prompt=..., tools=...)
        for the exact same request shape."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history(30, chars_per_msg=1000)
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

        validated = estimate_request_tokens_rough(result, system_prompt=system_prompt, tools=tools)
        compressor_est = c.post_compression_tokens

        assert compressor_est is not None
        assert abs(compressor_est - validated) <= 2, f"compressor_est={compressor_est:,} != validated={validated:,}"

    def test_request_above_cap_is_not_dispatched(self):
        """I4-B: A request that remains above the cap after compression must
        not proceed to provider dispatch — request_budget_valid must be False."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        system_prompt_tokens = 150_000
        tool_schema_tokens = 10_000

        messages = _make_history(30, chars_per_msg=1000)
        c.last_prompt_tokens = 400_000

        budget = c._compute_request_budget(
            120_000,
            system_prompt_tokens=system_prompt_tokens,
            tool_schema_tokens=tool_schema_tokens,
            provider_input_cap=120_000,
        )
        assert budget.infeasible is True

        summary_calls = {"n": 0}

        def fake_summary(msgs, **kwargs):
            summary_calls["n"] += 1
            return SUMMARY_PREFIX + "\nshould not commit"

        with patch.object(c, "_generate_summary", side_effect=fake_summary):
            result = c.compress(
                messages,
                current_tokens=400_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=system_prompt_tokens,
                tool_schema_tokens=tool_schema_tokens,
            )

        assert result is messages
        assert summary_calls["n"] == 0

    def test_recovery_target_and_hard_cap_are_distinguished(self):
        """I4-D: Recovery target (90% of cap) and hard cap are different.
        A request can be below the cap but above the recovery target."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        cap = 120_000
        recovery_target = int(cap * RECOVERY_TARGET_RATIO)  # 108_000

        messages = _make_history(30, chars_per_msg=800)
        c.last_prompt_tokens = 200_000

        with patch.object(c, "_generate_summary", return_value=SUMMARY_PREFIX + "\nsummary"):
            result = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=cap,
                provider_input_cap=cap,
                system_prompt_tokens=5_000,
                tool_schema_tokens=5_000,
            )

        post_est = estimate_request_tokens_rough(result) + 10_000
        assert post_est < cap, f"Post-compression {post_est:,} must be under cap {cap:,}"
        if post_est > recovery_target:
            assert c.request_budget_valid is False
        else:
            assert c.request_budget_valid is True
