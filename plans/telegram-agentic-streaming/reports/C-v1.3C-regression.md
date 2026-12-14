# C v1.3C — Regression

Sequential only.

## Commands

```bash
.venv/bin/python -m pytest \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_length_finish_reason_requests_continuation \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_length_thinking_exhausted_skips_continuation \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_length_empty_content_detected_as_thinking_exhausted \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_length_continuation_budget_exhausted_preserves_content \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_length_with_tool_calls_does_not_continue \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_anthropic_max_tokens_triggers_continuation \
  tests/run_agent/test_run_agent.py::TestRunConversation::test_normal_stop_does_not_request_continuation \
  -v --tb=short -n0

.venv/bin/python -m pytest \
  tests/run_agent/test_run_agent.py \
  tests/gateway/test_stream_consumer.py \
  tests/run_agent/test_streaming.py \
  -q --tb=line
```

## Results

| Suite | Result | Evidence |
|---|---|---|
| Length continuation focused | **7 passed** | `evidence/C-v1.3/length-continuation.txt` |
| run_agent + stream_consumer + streaming | **340 passed** | `evidence/C-v1.3/output-truncation-regression.txt` |

## Acceptance map

| Criterion | Status |
|---|---|
| Explicit output exhaustion → bounded auto-continue | Pass (all modes, no tools) |
| Content preserved & ordered | Pass (prefix join) |
| No repeated tool execution | Pass (tool_calls gated out) |
| No silent truncate (user notice after budget) | Pass |
| Cursor finalization preserved | Pass (stream_consumer still green) |
| No new regression in targeted suites | Pass |

## Remaining limitations

1. **3 continuation cap** then partial + notice — not infinite.  
2. Truncated **tool args** still do not continue (by design).  
3. Thinking-only length still aborts with budget message.  
4. Codex continuation tested via shared branch structure; dedicated codex fixture optional follow-up.  
5. Full `tests/` monolith not re-run this phase — recommend sequential full gateway + run_agent before deploy.
