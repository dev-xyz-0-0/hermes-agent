# C v1.1E — Telegram Message Lifecycle

**Class:** VERIFIED BY SOURCE / VERIFIED BY TEST / INFERRED measurements

## Surfaces interacting on one turn

| Surface | Mechanism | Throttle |
|---|---|---|
| Tool/reasoning progress | single progressive message; append lines; edit | 1.5s min between edits |
| Assistant stream draft | `GatewayStreamConsumer` separate message(s) | 0.3s / 40 chars |
| Final response | send or skip if `already_sent` | n/a |
| Typing | `_keep_typing` | ~2s |
| Approvals / clarify | separate messages + keyboards | n/a |

Ordering intent: stream segment finalize on tool boundary → progress lines → next stream segment. Progress and stream are **independent messages**, not interleaved into one bubble.

## Lifecycle checks

| Check | Status |
|---|---|
| Message creation | first progress `adapter.send` |
| Message editing | subsequent `edit_message` of accumulated lines |
| Update ordering | queue FIFO + single consumer task |
| Final reconciliation | `already_sent` + media path unchanged |
| Markdown/HTML | pre-existing format_message + plain fallback |
| Length | adapter MAX 4096; consumer split; progress uses full_text join (risk if enormous tool storms) |
| Flood control | edit fail → can_edit=False; send path RetryAfter |
| Retry-after | telegram adapter ≤5s wait on edit else fail |
| Deleted mid-edit | edit failure disables further progressive edits |
| Concurrent chat isolation | per-session_key agent + turn-local queues |
| Topic routing | `thread_id` metadata (TG forum/DM topic) — tested |
| Shutdown / cancel | progress_task.cancel(); consumer finish/cancel |
| Renderer failure → provider | no — queue only; exceptions isolated |

## Simulated API call volume (offline design estimate)

Assumptions: T tools, R reasoning emissions (~turn_seconds/1.5), stream on with S stream edits.

| Path | Calls (order-of-magnitude) |
|---|---|
| Progress | ≈ 1 send + (T_started + T_completed + R − 1) edits, coalesced by 1.5s → often ≪ event count |
| Stream | ≈ 1 send + S edits (0.3s) until finish |
| Worst naive | without throttle would be O(tokens); throttle caps |

**Measured in unit tests:** not live Telegram RPS; adapter mocks record sends/edits only. Soak against real API is **manual follow-up**.

## Queue growth

- Progress queue: unbounded `queue.Queue`; drained every 0.3s loop + 1.5s edit gate.
- Reasoning buffer: **capped 4000** (C v1.1).
- Stream consumer queue: unbounded put from worker; drained async (pre-existing).

**Residual risk:** pathological tool spam could enqueue many progress lines faster than 1.5s edits; memory grows with line list. Pre-existing pattern; completed lines increase volume ~2× under default `all`.

## Cross-platform note

Same progress lifecycle applies to Discord/Slack adapters with edit support. Platforms without edit fall back to multi-send (`can_edit=False` path).
