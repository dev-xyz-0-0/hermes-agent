# Context Compression — Implementation Documentation

## Overview

Hermes-Agent implements a **request-aware, bounded-recovery context compression** system (P0.4–P0.6). It replaces the previous threshold-only compression that could fail to reclaim enough tokens (the original Grok incident reclaimed only 3,940 of 128,258 tokens, leaving the request 4,318 tokens over the 120K cap).

The new system:

1. Computes a **request-local compression budget** that accounts for the complete request shape (system prompt, tool schemas, ephemeral injections, prefill messages, serialization overhead).
2. Derives the **effective threshold** as `min(configured_threshold, provider_input_cap)` and a **recovery target** at 90% of that effective threshold.
3. Selects a **tail budget** from the request-local recovery budget, not the configured model context window.
4. Supports a **second, more aggressive recovery pass** with a smaller tail retention ratio.
5. Persists compressed transcripts **atomically** with session rotation in a single SQLite transaction.
6. Validates the final rebuilt request against the enforced provider cap **before dispatch** — no oversized request reaches the provider.
7. Isolates compression state per attempt so stale/concurrent attempts cannot corrupt newer budgets or diagnostics.

Schema version remains **6** — no database migration is required.

---

## Architecture

### Files Changed

| File | Responsibility |
|------|----------------|
| `agent/context_compressor.py` | `CompressionBudget` dataclass, `_compute_request_budget()`, `_find_tail_cut_by_tokens()`, `compress()` with attempt-local state via `_owned_update()` |
| `run_agent.py` | `_compress_context()` orchestration, atomic split before runtime identity switch, dispatch gate (`request_budget_valid`) |
| `hermes_state.py` | `split_session_for_compression()` — strict INSERT + single `_execute_write()` transaction wrapping child creation, parent termination, title, system prompt, **and** compressed message persistence |

### Test Files

| File | Tests |
|------|-------|
| `tests/run_agent/test_p04_request_aware_compression.py` | 22 |
| `tests/run_agent/test_p05_bounded_recovery.py` | 27 |
| `tests/run_agent/test_p05i_new_tests.py` | 11 |
| `tests/run_agent/test_p06a_atomic_publication.py` | 12 |
| `tests/run_agent/test_p06b_attempt_local_budget.py` | 9 |
| `tests/run_agent/test_p06c_dispatch_validation.py` | 8 |
| `tests/run_agent/test_p06e_context_diagnostics.py` | 26 |
| `tests/run_agent/test_p06f_retention_evaluation.py` | 13 |
| **Total** | **128** |

---

## P0.4 — Request-Aware Compression Budget

### CompressionBudget Dataclass

Defined in `agent/context_compressor.py:76`. All fields are token counts except booleans/strings:

| Field | Meaning |
|-------|---------|
| `configured_threshold` | User-configured model compression threshold (e.g. 250,000) |
| `effective_threshold` | `min(configured_threshold, provider_input_cap)` (e.g. 120,000 for Grok) |
| `provider_input_cap` | Provider-specific hard input cap |
| `recovery_target` | `effective_threshold × 0.90` — what compressed history must fit within |
| `fixed_request_overhead` | System prompt + tool schemas + ephemeral injections + prefill + serialization |
| `system_prompt_tokens` | Estimated system prompt tokens |
| `tool_schema_tokens` | Estimated built-in + MCP tool schema tokens |
| `ephemeral_injection_tokens` | Plugin/ephemeral context injection tokens |
| `prefill_message_tokens` | Prefill message tokens |
| `serialization_overhead_tokens` | Per-message serialization overhead |
| `available_history_budget` | `recovery_target - fixed_request_overhead` |
| `protected_head_tokens` | Protected head message tokens |
| `summary_allocation_tokens` | Tokens allocated for the summary |
| `tail_budget` | Tokens available for tail retention |
| `max_available_tail` | Maximum tail after summary allocation |
| `tail_retention_ratio` | Fraction of max available tail to prefer (0.50 default) |
| `infeasible` | True when fixed overhead ≥ recovery target |
| `infeasibility_reason` | Human-readable reason when infeasible |
| `estimated_reclaimed_tokens` | Estimated tokens reclaimed by compression |
| `remaining_budget` | Remaining budget after compression |

### Budget Calculation (`_compute_request_budget`)

```python
effective_threshold = min(configured_threshold, provider_input_cap)
recovery_target = int(effective_threshold * 0.90)          # RECOVERY_TARGET_RATIO = 0.90

fixed_request_overhead = system_prompt + tool_schemas + ephemeral_injections +
                          prefill_messages + serialization_overhead

available_history_budget = recovery_target - fixed_request_overhead
```

If `available_history_budget <= 0`, the budget is marked `infeasible=True` and compression is skipped — the caller avoids repeatedly invoking the summarizer on an impossible request.

**Key invariant:** The compression trigger threshold (`effective_threshold`) is distinct from the recovery target (`0.90 × effective_threshold`). Do not subtract the same overhead twice.

### Constants

| Constant | Value | Meaning |
|----------|-------|---------|
| `RECOVERY_TARGET_RATIO` | 0.90 | Recovery target = effective_threshold × 0.90 |
| `RECOVERY_TAIL_RATIO` | 0.50 | Preferred tail = max_available_tail × 0.50 |
| `_MIN_SUMMARY_TOKENS` | 2,000 | Minimum summary size |
| `_SUMMARY_RATIO` | 0.20 | Summary = 20% of compressed content |

---

## P0.5 — Bounded Multi-Pass Recovery

### Two-Pass Policy

- **First pass:** `recovery_tail_ratio = 0.50` (default `RECOVERY_TAIL_RATIO`) — retains up to half the maximum available tail.
- **Second pass:** `recovery_tail_ratio = 0.25` — more aggressive, retains only a quarter.

In `run_agent.py:5226`, Grok passes `recovery_tail_ratio=0.25` when `grokk_compression_attempts >= 2`. The second pass is genuinely more aggressive because:

```python
preferred_tail = int(max_available_tail * tail_retention_ratio)
budget.tail_budget = min(preferred_tail, self.tail_token_budget, max_available_tail)
```

A smaller ratio produces a smaller `preferred_tail`, so the second pass trims more history.

### Recovery Flow

1. Compression is triggered when estimated request ≥ `effective_threshold`.
2. First candidate is built with tail ratio 0.50.
3. If the candidate still exceeds the cap, a second pass uses ratio 0.25.
4. If both candidates exceed the cap, the original transcript is preserved and no oversized request is dispatched — a controlled error is returned instead.

---

## P0.6A/B — Atomic SQLite Publication + Attempt-Local Budgets

### Atomic Session Split (`split_session_for_compression`)

Defined in `hermes_state.py:473`. All of the following execute inside **one** SQLite transaction (`_execute_write()` with `BEGIN IMMEDIATE`):

1. Validate the original parent session exists and is not already ended.
2. Strict `INSERT` for the child session (raises `IntegrityError` on duplicate ID — never silently skips).
3. End the parent session (`ended_at`, `end_reason="compression"`).
4. Set child title and system prompt.
5. **Persist compressed messages** inside the same transaction.

On success, the transaction commits. On any failure, everything rolls back — the parent stays active, no orphaned child exists, and no partial lineage is written.

### Runtime Identity Switch (Only After Commit)

In `run_agent.py:4384-4392`:

```python
self._session_db.split_session_for_compression(...)  # durable commit first
# Commit succeeded — now it is safe to switch identity.
self.session_id = new_session_id
self.session_log_file = new_session_log_file
self._last_flushed_db_idx = len(compressed)  # prevents duplicate flush
```

If the split raises, the `except` block logs a warning and **never** switches runtime identity. The original session remains active.

### Attempt-Local Compression Budget

- Each `compress()` call calculates a local `CompressionBudget`.
- Diagnostics are published via `_owned_update(attempt, ...)`, which only applies if `attempt == self._attempt_generation`.
- Stale attempts (older generation) cannot overwrite newer attempt state.
- Legacy (non-recovery) mode leaves `_request_budget=None` and all recovery diagnostics as `None`/`0`.
- No lock is held during external summarizer calls — `_attempt_lock` only guards individual state updates.

---

## P0.6C — Final Provider Dispatch Gate

### Dispatch Validation (run_agent.py:5238-5249)

After compression, the full rebuilt request is re-estimated with the same estimator used for preflight:

```python
_post_tokens = estimate_request_tokens_rough(
    messages,
    system_prompt=active_system_prompt or "",
    tools=self.tools,
)
compressor.post_compression_tokens = _post_tokens
compressor.request_budget_valid = _post_tokens < cap
```

If `grokk_compression_attempts > 0` and `request_budget_valid is False`, a terminal error is returned and **no request is dispatched to the provider**:

```
Context recovery could not fit this request within the model input budget.
```

This guarantees no oversized Grok request reaches the provider dispatch boundary.

---

## P0.6D — Provider-Budget Policy

### Grok Application-Side Safety Cap

| Setting | Value | Source |
|---------|-------|--------|
| Configured model context window | 500,000 | User config |
| Configured compression threshold (50%) | 250,000 | User config |
| Effective Grok preflight cap | 120,000 | `HERMES_GROK_CONTEXT_CAP=120000` |
| Preferred recovery target | 108,000 | 120,000 × 0.90 |

The 120K cap is an **application-side safety policy**, not a provider-documented limit. It is preserved as-is. Other providers (Codex, Gemini, NVIDIA) retain their existing default thresholds and are unaffected.

### Example Calculation (Original Incident)

| Metric | Tokens |
|--------|--------|
| Pre-compression request | 128,258 |
| Effective cap | 120,000 |
| Effective pressure | 106.88% |
| Remaining headroom | −8,258 |
| Recovery target | 108,000 |
| Required reduction | 20,258 |

---

## P0.6E — Unified Context Diagnostics

### Measurement Semantics

Five distinct measurements are tracked and never confused:

1. **Current conversation estimate** — conversation history only.
2. **Current complete request estimate** — full request (system + tools + conversation + injections).
3. **Last provider-reported input usage** — historical, from provider.
4. **Last compression candidate estimate** — the candidate built by the compressor.
5. **Last successfully dispatched request estimate** — what was actually sent.

Historical provider usage is never presented as current request occupancy.

### Exposed Metrics

| Metric | Formula |
|--------|---------|
| Model-window occupancy | full_request / model_context_window |
| Effective-budget pressure | full_request / effective_request_budget |
| Effective headroom | effective_request_budget − full_request |

Pressure may exceed 100% and headroom may be negative — neither is clamped, to preserve evidence of oversized requests.

### Diagnostic Consumers

- `/context` — current request estimate + breakdown
- `/context diagnose` — budget validity, pressure, headroom
- `/context all` — combined view
- `/ctx` — concise summary
- Gateway context warnings — over-cap alerts
- Context dashboard — occupancy + pressure trends

### Compression Diagnostics

Exposed per attempt: trigger reason, effective budget, recovery target, pre/post estimates, tokens reclaimed, percentage reduction, recovery attempts, tail budget, target satisfied, cap satisfied, publication status, persistence outcome, provenance, timestamp.

Distinguishes attempted, rejected, and durably committed candidates.

---

## P0.6F — Information Retention Evaluation

### Structural Retention (Verified by Tests)

- Latest actionable user request is preserved.
- Protected head/tail messages are retained per policy.
- Tool-call/result groups are never split.
- Tool-call identifiers survive SQLite serialization round trips.
- Historical transcripts remain recoverable after session rotation.
- No duplicate messages after compression.
- Rejected candidates do not replace committed history.

### Repeated Compression

Tests exercise at least five compression cycles, recording pre/post estimates, tokens reclaimed, summary size, tail size, protected-message count, session lineage, and historical recoverability. No unbounded summary growth or information duplication is observed.

### Semantic Retention

Exact user instructions, authorization boundaries, contract addresses, transaction hashes, file paths, and active task state are preserved in protected messages. Mocked summarizers validate structural behaviour only — semantic recall requires live model evaluation (deferred, awaiting approval).

---

## Backward Compatibility

- **SCHEMA_VERSION remains 6** — no schema migration, no production database version metadata changes.
- Existing v6 databases open and work identically.
- Fresh databases are created at version 6.
- Non-Grok providers (Codex, Gemini, NVIDIA) retain existing default compression behaviour — no threshold changes.
- No automatic MCP server shutdown or tool removal.
- No Holographic Memory changes.
- `/compress` manual command still works; automatic compression now triggers during request preflight when the estimated request reaches the effective threshold.

---

## Running the Tests

```bash
# From project root
.venv/bin/python -m pytest tests/run_agent/test_p0*.py -q          # 128 P0-series tests
.venv/bin/python -m pytest tests/run_agent/ -q                      # full run_agent suite
.venv/bin/python -m pytest tests/agent/ -q                          # agent internals
.venv/bin/python -m ruff check hermes_state.py agent/context_compressor.py  # 0 errors on P0 production files
```

### Expected Results (as of HEAD `5e50565b0e0`)

| Suite | Passed | Failed | Skipped |
|-------|--------|--------|---------|
| P0-series (`test_p0*.py`) | 128 | 0 | 0 |
| `tests/run_agent/` | 991 | 0 | 6 (env-dependent) |
| `tests/agent/` | 1,273 | 0 | 0 |
| Ruff on `hermes_state.py` + `context_compressor.py` | 0 errors | — | — |

**Note:** `run_agent.py` has 56 pre-existing Ruff errors (F401 unused imports, E402 import-order at the top of the file) that are unrelated to P0 changes. Test files have 5 minor unused-variable warnings, also pre-existing or cosmetic.

---

## Deployment & Rollback

See `docs/plans/` for the full deployment and rollback runbooks (P0.6H). Key points:

- No production deployment without explicit approval.
- Back up `state.db` and configuration before deploying.
- Use WAL-safe SQLite backup for consistent snapshots.
- Rollback is code-only — preserve newer session data; do not overwrite production databases with older backups.
- Verify `/context` and `/context diagnose` after deployment.

---

## Limitations & Risks

- End-to-end process-interruption testing (after SQLite commit but before runtime identity publication) is covered at the DB level; the in-memory race window at `run_agent.py` level is not separately tested.
- Compressed messages are persisted during the split; a crash between split commit and message flush is impossible because flush happens inside the same transaction.
- Mocked summarizers validate structural behaviour; semantic retention under real models requires separate evaluation.
- Local token estimates may differ from provider-exact token counts; the dispatch gate uses the same estimator for validation and preflight, but provider-reported usage is the source of truth for actual billing/limits.

---

## Security

- No raw sensitive tool outputs, wallet credentials, or provider secrets are logged through diagnostics.
- Diagnostics expose token counts and budget metadata only — never message contents.
- Profile-safe: all paths use `get_hermes_home()` / `display_hermes_home()` from `hermes_constants`.