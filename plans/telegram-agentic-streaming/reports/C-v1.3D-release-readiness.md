# C v1.3D — Release Readiness

## Decision: **CONDITIONAL GO**

Ship the combined **stream finalization + output-length continuation** patches after deploy + live long-answer smoke. Offline coverage is strong; no live re-validation yet in this session.

Not full unconditional GO solely because live Telegram re-smoke of Test-3-style long answers is still pending on the operator host.

## What is fixed

### B — Stream finalization
- Sticky `▉` + suppressed full final after timeout/cancel  
- `stream_completed` gate; 30s wait  

### C — Output truncation  
- Auto-continue on explicit output exhaustion for **chat / Anthropic / Codex**  
- ≤3 attempts; join prefix; notice on exhaust  
- No tool_call continue; no tool replay  

## Mode matrix

| API mode | length / max_tokens / max_output_tokens | Auto-continue |
|---|---|---|
| chat_completions | `finish_reason=length` | Yes (no tools) |
| anthropic_messages | `stop_reason=max_tokens` → length | Yes (no tools) |
| codex_responses | incomplete + max_output_tokens → length | Yes (no tools) after content extract fix |

## Acceptance criteria

| Criterion | Status |
|---|---|
| All supported modes handle explicit output exhaustion | Pass (offline) |
| No silent truncation (notice or continue) | Pass |
| No duplicate streaming prefix on successful continue | Pass (test) |
| No unintended tool replay | Pass (Codex + chat tool_calls tests) |
| Session/history persistence of continue join | Pass |
| Recovery/compression preserved | Pass (281) |
| Gateway regressions | Pass (2391) |
| Cursor clean finalization | Pass (stream_consumer) |

## Remaining limitations

1. Max 3 continuations then partial + notice  
2. Truncated **with tool_calls** does not continue  
3. Thinking-only length still budget message  
4. Incomplete stream may still emit full final after partial draft (duplicate head trade-off)  
5. Full `tests/` monolith optional  
6. Live smoke not re-run here  

## Changed files (production)

- `run_agent.py`  
- `gateway/run.py`  
- `gateway/stream_consumer.py`  

## Tests

- `tests/run_agent/test_run_agent.py`  
- `tests/run_agent/test_run_agent_codex_responses.py`  
- `tests/gateway/test_stream_consumer.py`  

## Stop

No commit/push/live API/gateway restart from this phase.
