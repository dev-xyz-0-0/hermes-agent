# Architecture — Adaptive Context Compression & Streaming Reliability

## Before

The Hermes Agent had a primarily reactive, single-threshold compression model:
- Compression triggered when `prompt_tokens >= threshold_tokens` (configured threshold_percent of context window)
- Fixed threshold with no utilization bands
- No differentiation between pruning, compression, and emergency recovery actions
- Tool results pruned by message count only (`protect_last_n * 3`), no token budget
- No rolling checkpoint — each compaction summarized middle turns from scratch
- No artifact externalization — oversized tool results filled context
- No adaptive policy — fixed threshold, no hysteresis or cooldowns beyond route cooldown
- Memory injection not separated from active conversation context

## After

A layered, adaptive context management system:

```
L0 — Essential system instructions
L1 — Active user objective and constraints
L2 — Recent conversation and active tool operations
L3 — Rolling session checkpoint (incrementally updated)
L4 — Relevant Holographic Memory facts (bounded injection)
L5 — Externalized historical artifacts (retrievable on demand)
```

### Components

1. **Context budget accounting** (`CompressionBudget`): system_prompt, tool_schemas, memory_injection, ephemeral_injection, conversation_history, tool_results, prefill, serialization_overhead, reserved_output. No double-counting.

2. **Adaptive utilization bands**: 50% (normal), 50-70% (deterministic pruning), 70-90% (proactive incremental compression), 90-100% (emergency recovery), 100%+ (block). With hysteresis and cooldowns.

3. **Dynamic tool schema management**: Task-relevant schema loading, active tool pinning, deduplication.

4. **Tool-output budgeting** (`tool_output_budget.py`): Per-category max inline tokens, artifact externalization for oversized results.

5. **Artifact store** (`context_artifacts.py`): Session-scoped SQLite store, namespace isolation, path traversal protection, retention, cleanup, restricted permissions.

6. **Rolling summary** (`rolling_summary.py`): Structured checkpoint, incremental summarization, generation fencing.

7. **Memory context integration**: Configurable injection budgets, dedup against rolling checkpoint, namespace isolation.

8. **Deterministic recovery** (`recovery_runtime.py`, `execution_state.py`): Bounded recovery pipeline without LLM dependency.

9. **Streaming reliability** (`streaming.py`): Separate watchdogs for compression, provider inference, streaming idle, overall deadline.

## Backward compatibility

- Legacy compression behavior preserved when `compression.adaptive.enabled: false` (default)
- All existing config keys remain valid
- All existing public interfaces unchanged
- Opt-in adaptive features
