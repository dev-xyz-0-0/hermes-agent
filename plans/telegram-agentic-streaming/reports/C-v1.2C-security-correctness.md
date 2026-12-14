# C v1.2C — Final Security and Correctness Checks

**Class:** VERIFIED BY SOURCE

## Reasoning exposure

| Check | Status |
|---|---|
| Only text already fired via `_fire_reasoning_delta` (displayable provider fields) | Pass |
| Encrypted Codex items not live-forwarded | Pass |
| `_thinking` / `reasoning.available` filtered | Pass |
| show_reasoning opt-in (default false) | Pass |
| Telegram-only live path (C v1.2) | Pass |
| Buffer cap 4000 + cursor clamp after truncation | Pass |
| Force flush does not invent success from cancelled turns — flushes remaining **text already received** | Pass |
| Callback cleared to None when gates off / non-Telegram | Pass |

**Sanitize note:** snippets go through existing Telegram MD→plain fallback. No new redaction pass (same as C v1.1F residual).

## Tool completion correctness

| Check | Status |
|---|---|
| is_error drives ❌ vs ✅ | Pass |
| Heuristic limits documented (`_detect_tool_failure`) | Pass — unchanged |
| No tool re-execution from renderer | Pass |
| Approval/clarify workflows untouched | Pass |

## Cancellation / fallback

| Check | Status |
|---|---|
| progress_task cancelled on turn end | Pass (pre-existing) |
| reasoning flush in finally always runs (even on exception path after unregister) | Pass |
| Cached agent stale callback cleared each turn | Pass |
| Provider recovery policies untouched | Pass |

## Remaining known limitations

1. Heuristic false ✅ for unstructured soft failures.  
2. Live 💭 + post-hoc block may both show.  
3. Streaming drafts still multi-platform when `streaming.enabled` (pre-existing; not part of C v1 agentic surfaces).  
4. Progress line list unbounded under extreme tool storms (pre-existing amplification only on TG completed lines).
