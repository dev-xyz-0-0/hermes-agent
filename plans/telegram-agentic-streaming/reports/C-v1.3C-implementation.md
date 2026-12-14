# C v1.3C — Implementation

## Change

**File:** `run_agent.py` (length handling block inside `run_conversation`)

Unify automatic continuation for **all `api_mode` values** when:

1. `finish_reason == "length"` (after provider mapping)
2. not thinking-exhausted
3. assistant message extractable
4. **no tool_calls** on the truncated message

### Behavior

1. Append interim assistant message to history  
2. Accumulate `truncated_response_prefix`  
3. If attempts `< 3` and not interrupted → inject system continue user message → `restart_with_length_continuation`  
4. On successful later stop: join prefix + final (`truncated_response_prefix + final_response`)  
5. On budget exhaust: return concatenated partial + explicit truncation notice  
6. On tool_calls at length: keep rollback (no continue)  
7. Preserve prior partial prefix on rollback when available  

### Non-changes

- No max_tokens config increase  
- No provider adapter rewrites  
- No new dependencies / event bus  
- Stream finalization patch retained  
- Recovery / compression policies unchanged  

## Tests added

`tests/run_agent/test_run_agent.py` — `TestRunConversation`:

| Test | Covers |
|---|---|
| `test_length_continuation_budget_exhausted_preserves_content` | 3 attempts, partial kept + notice |
| `test_length_with_tool_calls_does_not_continue` | no tool exec on length+tools |
| `test_anthropic_max_tokens_triggers_continuation` | Anthropic path continues |
| `test_normal_stop_does_not_request_continuation` | stop → single call |

Existing `test_length_finish_reason_requests_continuation` still green.
