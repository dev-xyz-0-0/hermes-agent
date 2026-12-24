# Phase P2 — Tool-output budgeting and artifact externalization

## Status: IN_PROGRESS

## Objectives

Prevent large tool responses from dominating conversation history by:

1. **P2.1 — Configurable output budgets**: Token-based per-category budgets for tool results (shell, source_code, rpc, web, memory, default).
2. **P2.2 — Local artifact storage**: Externalize oversized results into a session-scoped artifact store under `~/.hermes/context_artifacts/<namespace>/<session_id>/` with SQLite metadata, namespace isolation, path traversal protection, retention limits, and controlled retrieval.
3. **P2.3 — Deterministic pruning**: Token-budget-aware pruning that preserves unresolved tool operations and recent important results.

## Acceptance criteria

- Oversized shell, JSON, RPC and source-code responses are truncated/externalized within budget.
- Complete artifact retrieval works via pagination, line ranges, and structured field selection.
- Namespace isolation is enforced; path traversal is rejected.
- Retention and cleanup remove expired artifacts.
- Error information (exit codes, structured fields) is preserved in previews.
- Valid tool-call/result pairing is maintained after truncation/externalization.
- Bounded artifact retrieval does not leak sensitive content.
- Concurrent session safety is maintained.

## Source files inspected

- `tools/tool_result_storage.py` — existing Layer 2/3 char-based persistence (sandbox writes)
- `tools/budget_config.py` — BudgetConfig dataclass (char-based thresholds)
- `agent/tool_executor.py` — tool execution and result normalization boundary
- `agent/context_compressor.py` — `_prune_old_tool_results` (count-based pruning)
- `hermes_constants.py` — `get_hermes_home()`, `display_hermes_home()` (profile-safe paths)

## Source files modified

- `agent/tool_output_budget.py` — NEW: token-based output budgets per tool category
- `agent/context_artifacts.py` — NEW: session-scoped artifact store with SQLite metadata
- `agent/tool_executor.py` — integrate budget enforcement at result normalization boundary
- Tests: `tests/test_tool_output_budget.py`, `tests/test_context_artifacts.py`, `tests/test_context_pruning.py`

## Architectural decisions

- Reuse existing `tool_result_storage.py` char-based persistence as Layer 2; add token-based Layer on top for context-pressure decisions.
- Artifact store uses `get_hermes_home()` for profile-safe paths, never hardcoded `~/.hermes`.
- SQLite for artifact metadata (no SQLAlchemy/Alembic).
- Budgets are in tokens (estimated via `estimate_tokens_rough`), configurable via `compression.tool_output.*` config section.
- Opt-in via `compression.tool_output.enabled: false` default.

## Tests added or updated

- `tests/test_tool_output_budget.py` — budget enforcement per category, no double counting, config defaults
- `tests/test_context_artifacts.py` — store/retrieve/list/cleanup, namespace isolation, path traversal rejection, retention
- `tests/test_context_pruning.py` — token-budget-aware pruning, unresolved tool op preservation

## Exact test commands and results

TBD — to be run after implementation.

## Performance measurements

TBD

## Known limitations

- None yet

## Remaining work

- Implement `agent/tool_output_budget.py`
- Implement `agent/context_artifacts.py`
- Integrate into tool_executor.py result normalization
- Write and run tests
- Update PROGRESS.md
