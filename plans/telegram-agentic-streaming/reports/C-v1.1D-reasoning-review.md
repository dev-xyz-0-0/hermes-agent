# C v1.1D — Live Reasoning Review

**Class:** VERIFIED BY SOURCE / VERIFIED BY TEST

## Payload taxonomy

| Kind | Forwarded live? | Evidence |
|---|---|---|
| User-displayable reasoning/thinking **text deltas** | Yes (if gated) | CC `reasoning_content`/`reasoning`; Anthropic `thinking_delta`; Codex reasoning deltas via fire helper |
| Post-hoc `last_reasoning` string | Not via callback; optional final prepend | `gateway/run.py` show_reasoning block |
| Encrypted / opaque Codex reasoning items | **No** live | retained for multi-turn only in normalize |
| Internal `_thinking` tool_progress event | **Filtered** | progress_callback early return |
| `reasoning.available` tool_progress event | **Filtered** | same |
| Diagnostic / recovery strings | via `status_callback`, not reasoning_callback | unchanged |

## Gating

Live 💭 requires **all** of:

1. `display.show_reasoning: true` (`self._show_reasoning`)
2. `display.tool_progress != off` (progress queue exists)
3. Provider actually emits text deltas into `_fire_reasoning_delta`

If (1) only: post-hoc prepend may still apply; no live snippets.

## Throttle / buffer (C v1.1)

| Property | Value | Scope |
|---|---|---|
| Emit interval | 1.5s | per turn closures |
| Snippet | last non-empty line, max 120 chars | |
| Buffer cap | 4000 chars | drop oldest prefix |
| Emitted cursor | `_reasoning_emitted_len` | prevents duplicate flush |
| Final flush | `force=True` in `finally` after `run_conversation` | |
| Concurrent sessions | separate `_run_agent` stacks | no shared throttle |
| Turn reset | new closures each call | |

### Defect fixed

Without force-flush, a single late/short reasoning burst never appeared (interval never elapsed). Test: `test_reasoning_final_flush_without_throttle_wait`.

## Duplication with post-hoc

| Mode | Live | Post-hoc |
|---|---|---|
| show_reasoning off | no | no |
| show_reasoning on | throttled 💭 tails during turn | full (≤15 lines) block before final answer |

**Known UX:** live snippets + post-hoc full block can both appear. Acceptable for v1; optional future suppress if `reasoning_streamed`. Not changed in C v1.1 (non-feature phase).

## Interrupt / recovery / fallback

| Event | Live reasoning behavior |
|---|---|
| User cancel | finally force-flush residual; agent interrupt stops further deltas |
| Stream timeout recovery | new attempt; prior progress message may already show snippets |
| Model fallback | status lifecycle path separate; reasoning_callback remains same agent attrs after runtime swap if not rebuilt |
| Empty deltas | ignored (`if not text`) |
| Large/fragmented | buffer+cap+throttle |

Does **not** alter provider reasoning request flags or replay of encrypted items.

## Provider compatibility (Hermes-side)

| Provider path | Live text possible |
|---|---|
| chat_completions (OpenRouter, Nous, Gemini-compat, NVIDIA-compat) | If upstream sends reasoning fields |
| anthropic_messages | thinking_delta when thinking enabled |
| codex_responses / xAI | if reasoning delta events present |
| Providers with no reasoning fields | silent (no snippets) — VERIFIED structure, live wire **UNVERIFIED** |

## Security note

Snippets are model-authored text. They pass through the same send/edit Markdown path as tool progress (Telegram falls back to plain on parse failure). See C-v1.1F.
