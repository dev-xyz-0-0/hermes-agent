# C v1.3E — Regression

Sequential runs only.

## Commands

```bash
.venv/bin/python -m pytest tests/gateway/test_stream_consumer.py -v --tb=short -n0
.venv/bin/python -m pytest \
  tests/gateway/test_stream_consumer.py \
  tests/gateway/test_run_progress_topics.py \
  tests/gateway/test_update_streaming.py \
  tests/run_agent/test_streaming.py -q --tb=line
```

## Results

| Suite | Result | Evidence |
|---|---|---|
| stream_consumer (incl. C v1.3 finalization) | **26 passed** | `evidence/C-v1.3/stream-consumer.txt` |
| targeted combo | **129 passed** | `evidence/C-v1.3/targeted-regression.txt` |

## New tests

| Test | Intent |
|---|---|
| `test_finish_removes_cursor_and_marks_stream_completed` | clean finish |
| `test_cancel_after_cursor_draft_does_not_mark_stream_completed` | timeout/cancel must not claim completion; strip cursor |
| `test_finish_after_small_final_delta_delivers_full_text` | sub-threshold final chunk |
| `test_gateway_already_sent_gate_requires_stream_completed` | gate contract |

## Not run this phase

Full `tests/gateway/` monolith (already green at C v1.2 2387; recommend single sequential re-run before deploy).

## Live network

None.
