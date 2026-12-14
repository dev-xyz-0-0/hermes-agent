# C v1.3C — Output Truncation Root Cause

**Class:** VERIFIED BY SOURCE / VERIFIED BY TEST

## Finding

Hermes **already had** automatic length continuation — but only for a **narrow** path.

### Existing mechanism (pre-fix)

`run_agent.py` ~5592–5686:

| Condition | Behavior |
|---|---|
| `finish_reason == "length"` | enter length path |
| thinking-only content | user-facing budget-exhausted message (no continue) |
| `api_mode == "chat_completions"` AND no tool_calls | continue up to 3 times; join prefix |
| else (incl. Anthropic / Codex text-only length) | **rollback / fail — no continuation** |

Provider signals already normalized to `finish_reason == "length"`:

| Provider | Signal | Mapped |
|---|---|---|
| OpenAI chat | `finish_reason="length"` | direct |
| Anthropic | `stop_reason="max_tokens"` | → `"length"` |
| Codex/Responses | `incomplete` + `max_output_tokens`/`length` | → `"length"` |

Gemini MAX_TOKENS via OpenAI-compat finishes as chat `length` when using that path.

### Defect

Text-only truncated answers on **Anthropic messages** and **Codex responses** (and any non-chat path) hit the rollback branch and returned incomplete/empty finals — users manually typed “continue”.

Chat completions path already worked (test `test_length_finish_reason_requests_continuation`).

### Distinguishes (correctly preserved)

| Not output exhaustion | Handling |
|---|---|
| Context overflow | compression / budget recovery (separate) |
| Stream transport cancel / missing completed | stream consumer / recovery (C v1.3B) |
| Thinking budget fully consumed | exhaustion message, no continue |
| Truncated **tool_calls** | no continue (avoids incomplete args / re-exec) |

## Interaction with stream finalization (C v1.3B)

Continuation happens **inside** `run_conversation` before `consumer.finish()`. Multiple length parts stream into the same consumer; cursor still removed only on clean `_DONE`. Both patches complement.
