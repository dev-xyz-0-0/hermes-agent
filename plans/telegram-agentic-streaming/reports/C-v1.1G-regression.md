# C v1.1G — Regression Results

**Environment:** `.venv/bin/python` 3.13.18 · offline · no live Telegram/providers  
**Date:** 2026-12-14

## Commands and results

### 1. Progress topics (C v1 + C v1.1)

```bash
.venv/bin/python -m pytest tests/gateway/test_run_progress_topics.py -v --tb=short -n0
```

**Result:** `19 passed in 83.79s`  
**Evidence:** `evidence/C-v1.1/progress-topics.txt`

### 2. Targeted streaming + telegram interactive

```bash
.venv/bin/python -m pytest \
  tests/gateway/test_run_progress_topics.py \
  tests/gateway/test_stream_consumer.py \
  tests/gateway/test_update_streaming.py \
  tests/gateway/test_verbose_command.py \
  tests/gateway/test_telegram_approval_buttons.py \
  tests/gateway/test_telegram_clarify_buttons.py \
  tests/gateway/test_telegram_format.py \
  tests/run_agent/test_streaming.py \
  tests/agent/test_subagent_progress.py -q --tb=line
```

**Result:** `264 passed in 44.09s`  
**Evidence:** `evidence/C-v1.1/targeted-regression.txt`

### 3. Full gateway suite

```bash
.venv/bin/python -m pytest tests/gateway/ -q --tb=line
```

**Result:** `2381 passed, 4 skipped, 17 warnings in 103.36s`  
**Evidence:** `evidence/C-v1.1/full-gateway.txt`  
Warnings: third-party lark_oapi datetime deprecations; tirith tar filter — **pre-existing / env**, not C v1.

### 4. P0 baseline suite re-run (overlap noted)

```bash
.venv/bin/python -m pytest \
  tests/run_agent/test_streaming.py \
  tests/run_agent/test_streaming_characterization.py \
  tests/run_agent/test_p05_bounded_recovery.py \
  tests/run_agent/test_p04_request_aware_compression.py \
  tests/run_agent/test_context_pressure.py \
  tests/agent/test_context_compressor.py \
  tests/gateway/test_model_switch_runtime_recovery.py \
  tests/gateway/test_empty_model_recovery.py \
  tests/agent/test_subagent_progress.py -q --tb=line
```

**Result:** `240 passed in 12.85s`  
**Evidence:** `evidence/C-v1.1/p0-baseline-rerun.txt`

### 5. Broader agent + ACP

```bash
.venv/bin/python -m pytest tests/run_agent/ tests/agent/test_error_classifier.py tests/acp/ -q --tb=line
```

**Result:** `1216 passed, 6 skipped in 84.53s`  
**Evidence:** `evidence/C-v1.1/broader-agent-acp.txt`

### 6. Ruff (changed files)

```bash
.venv/bin/python -m ruff check gateway/run.py tests/gateway/test_run_progress_topics.py
```

**Result:** 10 findings — **all pre-existing** (E402 imports, unused `is_voice`, undefined `event` at queued-message path L8725). **No new ruff issues on C v1 lines.**  
**Evidence:** `evidence/C-v1.1/ruff.txt`

## Comparison vs reported baselines

| Baseline | Reported | C v1.1 observation |
|---|---|---|
| P0 targeted chunks | 178 + 315 | Re-run subset 240 + overlapping streaming green |
| C v1 targeted | 99 | Expanded to 264 targeted / 19 progress-only |
| Full gateway | not in P0 | **2381 passed, 4 skipped** |

## Failures

**None** attributed to C v1/C v1.1.

## Unique coverage note

Suites overlap (streaming appears in multiple runs). Do not sum pass counts as unique tests. Authoritative unique surfaces:

- Full `tests/gateway/`: 2381  
- `tests/run_agent/` + error_classifier + acp: 1216  
- Progress topics file: 19
