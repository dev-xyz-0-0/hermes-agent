"""Characterization tests for agent/execution_state.py (Phase 6)."""

import threading

import run_agent


class TestIterationBudgetCharacterization:
    def test_consume_refund_exhaustion(self):
        budget = run_agent.IterationBudget(2)
        assert budget.max_total == 2
        assert budget.used == 0
        assert budget.remaining == 2

        assert budget.consume() is True
        assert budget.used == 1
        assert budget.remaining == 1

        assert budget.consume() is True
        assert budget.used == 2
        assert budget.remaining == 0

        assert budget.consume() is False
        assert budget.used == 2
        assert budget.remaining == 0

        budget.refund()
        assert budget.used == 1
        assert budget.remaining == 1

        # Refund at 0 does not go negative
        budget.refund()
        budget.refund()
        assert budget.used == 0
        assert budget.remaining == 2

    def test_concurrent_budget_consumption_and_shared_ownership(self):
        budget = run_agent.IterationBudget(50)
        results = []
        lock = threading.Lock()

        def worker():
            local_ok = 0
            for _ in range(20):
                if budget.consume():
                    local_ok += 1
            with lock:
                results.append(local_ok)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert sum(results) == 50
        assert budget.used == 50
        assert budget.remaining == 0


class TestCheckpointAndFenceCharacterization:
    def test_recovery_checkpoint_fields_and_defaults(self):
        cp = run_agent._RecoveryCheckpoint(
            session_id="s1",
            turn=3,
            messages=[{"role": "user", "content": "hi"}],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=123.45,
            todo_state=None,
            completed_tool_ids=frozenset({"tc-1"}),
        )
        assert cp.session_id == "s1"
        assert cp.turn == 3
        assert cp.persisted is False
        assert cp.completed_tool_ids == frozenset({"tc-1"})

    def test_compression_fence_defaults(self):
        fence = run_agent._CompressionFence("sess-1", 4)
        assert fence.session_id == "sess-1"
        assert fence.generation == 4
        assert fence.active is True


class TestCompletionAndResultBuilderCharacterization:
    def test_compute_completion_status_boundaries(self):
        from agent.execution_state import compute_completion_status

        assert compute_completion_status("ok", 1, 5, None) is True
        assert compute_completion_status("", 0, 5, None) is True
        assert compute_completion_status(None, 1, 5, None) is False
        assert compute_completion_status("ok", 5, 5, None) is False
        assert compute_completion_status("ok", 1, 5, "model_timeout") is False

    def test_build_conversation_result_contract_and_optional_fields(self):
        from agent.execution_state import build_conversation_result

        base = build_conversation_result(
            final_response="done",
            last_reasoning="thought",
            messages=[{"role": "assistant", "content": "done"}],
            api_call_count=2,
            completed=True,
            interrupted=False,
            response_previewed=True,
            model="m",
            provider="p",
            base_url="u",
            session_input_tokens=10,
            session_output_tokens=20,
            session_cache_read_tokens=1,
            session_cache_write_tokens=2,
            session_reasoning_tokens=3,
            session_prompt_tokens=11,
            session_completion_tokens=22,
            session_total_tokens=33,
            last_prompt_tokens=11,
            session_estimated_cost_usd=0.01,
            session_cost_status="estimated",
            session_cost_source="catalog",
        )
        assert base["completed"] is True
        assert base["partial"] is False
        assert "terminal_error" not in base
        assert "original_failure" not in base
        assert "recovery_failure" not in base
        assert "recovery_checkpoint" not in base

        cp = run_agent._RecoveryCheckpoint(
            session_id="s1",
            turn=1,
            messages=[],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure="rate_limit",
            recovery_attempt=1,
            recovery_deadline=100.0,
            todo_state=None,
            completed_tool_ids=frozenset(),
            persisted=True,
        )
        with_recovery = build_conversation_result(
            final_response="recovered",
            last_reasoning=None,
            messages=[],
            api_call_count=1,
            completed=True,
            interrupted=False,
            response_previewed=False,
            model="m",
            provider="p",
            base_url="u",
            session_input_tokens=0,
            session_output_tokens=0,
            session_cache_read_tokens=0,
            session_cache_write_tokens=0,
            session_reasoning_tokens=0,
            session_prompt_tokens=0,
            session_completion_tokens=0,
            session_total_tokens=0,
            last_prompt_tokens=0,
            session_estimated_cost_usd=0.0,
            session_cost_status="none",
            session_cost_source="none",
            terminal_error=None,
            original_failure="model_timeout",
            recovery_failure="rate_limit",
            recovery_checkpoint=cp,
            recovery_attempts=2,
        )
        assert "terminal_error" not in with_recovery
        assert with_recovery["original_failure"] == "model_timeout"
        assert with_recovery["recovery_failure"] == "rate_limit"
        assert with_recovery["recovery_checkpoint"] is True
        assert with_recovery["recovery_attempts"] == 2
        assert with_recovery["checkpoint_persisted"] is True


class TestRecoveryCheckpointHelpersCharacterization:
    def test_collect_completed_tool_ids_filters_and_dedups(self):
        from agent.execution_state import collect_completed_tool_ids

        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "tool", "tool_call_id": "tc-1", "content": "a"},
            {"role": "tool", "tool_call_id": "", "content": "skip"},
            {"role": "assistant", "content": "mid", "tool_call_id": "ignored"},
            {"role": "tool", "tool_call_id": "tc-2", "content": "b"},
            {"role": "tool", "tool_call_id": "tc-1", "content": "dup"},
        ]
        assert collect_completed_tool_ids(msgs) == frozenset({"tc-1", "tc-2"})

    def test_build_recovery_checkpoint_deep_copies_inputs(self):
        from agent.execution_state import build_recovery_checkpoint

        msgs = [{"role": "tool", "tool_call_id": "tc-1", "content": "ok"}]
        hist = [{"role": "user", "content": "prev"}]
        cp = build_recovery_checkpoint(
            session_id="s1",
            turn=2,
            messages=msgs,
            conversation_history=hist,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=50.0,
            todo_state="todos",
        )
        msgs.append({"role": "user", "content": "mutated"})
        hist.append({"role": "user", "content": "mutated"})
        assert len(cp.messages) == 1
        assert len(cp.conversation_history) == 1
        assert cp.completed_tool_ids == frozenset({"tc-1"})
        assert cp.persisted is False
