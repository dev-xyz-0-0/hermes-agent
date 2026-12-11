# Phase 11D-A — Conversation Lifecycle Plan

## P11D-A.0 — Lifecycle Analysis
`AIAgent.run_conversation()` currently spans lines 4654–7540 (`2,887` lines) in `run_agent.py`.

### Contiguous Lifecycle Stages
1. **Initialization (lines 4684–4773, 90 lines):** Safe stdio installation, primary runtime restoration, surrogate sanitization, stream/persist callback setup, task ID generation, per-turn retry counter resets, pre-turn dead-connection cleanup, `IterationBudget` creation, turn-start logging, `messages` list copy, usage anchor restoration, budget warning stripping, todo store hydration, and `_user_turn_count` increment.
2. **Main Execution, Retry, and Checkpoint Recovery Loop (lines 4774–7419):** Retained in `run_agent.py` (out of scope for P11D-A).
3. **Finalization (lines 7420–7540, 121 lines):** `post_llm_call` plugin hook, `last_reasoning` extraction, `build_conversation_result(...)`, `_response_was_previewed` reset, `interrupt_message` attachment, `clear_interrupt()`, `_stream_callback` reset, skill-review trigger, memory manager sync/prefetch, background review spawn, `on_session_end` plugin hook, and `return result`.

## P11D-A.1 — State Ownership Classification
- **Agent-wide persistent state (owned by `AIAgent`):** `session_id`, `model`, `provider`, `base_url`, `platform`, `api_mode`, `max_iterations`, `_turns_since_memory`, `_iters_since_skill`, `_user_turn_count`, `_skill_nudge_interval`, `valid_tool_names`, `_todo_store`, `_memory_manager`, `context_compressor`, `session_*` token/cost counters, `iteration_budget`, `_interrupt_message`, `_response_was_previewed`, `_stream_callback`, `_persist_user_message_idx`, `_persist_user_message_override`, `_turn_base_usage_anchor`, per-turn retry counters.
- **Conversation-local state:** `effective_task_id`, `messages`, `user_message`, `persist_user_message`, `original_user_message`, `final_response`, `api_call_count`, `completed`, `interrupted`, `terminal_error`, `original_failure`, `recovery_failure`, `recovery_checkpoint`, `recovery_attempts`, `_should_review_memory`.
- **Reused primitives from `agent/execution_state.py`:** `IterationBudget`, `build_conversation_result`.

## P11D-A.2 — Runtime Interfaces
`agent/conversation_runtime.py` defines two narrow, non-runtime-checkable `typing.Protocol` interfaces:
- `ConversationInitRuntime` (per-turn initialization)
- `ConversationFinalizeRuntime` (per-turn finalization)
Both have per-call lifetime only and never store `AIAgent` references persistently.
