# C v1.1B — Configuration Compatibility

**Class:** VERIFIED BY TEST (+ source)

## Supported flags (no new keys)

| Key | Default | Effect on C v1 surfaces |
|---|---|---|
| `display.tool_progress` | `all` | off disables **all** chat progress (started/completed/tool_gen/live 💭) |
| `display.show_reasoning` | `false` | enables live 💭 **and** existing post-hoc prepend |
| `streaming.enabled` | `false` | token drafts + enables tool_gen preparing line when progress on |
| `streaming.transport` | `edit` | stream consumer on iff enabled and ≠ `off` |

Also honors `HERMES_TOOL_PROGRESS_MODE` env fallback (pre-existing).

## Matrix (executed offline)

| tool_progress | streaming | show_reasoning | started | completed | tool_gen | live 💭 | post-hoc* |
|---|---|---|---|---|---|---|---|
| off | false | false | — | — | — | — | — |
| off | true | true | — | — | — | — | yes if last_reasoning |
| all | false | false | Y | Y | — | — | — |
| all | true | false | Y | Y | Y | — | — |
| all | false | true | Y | Y | — | Y | yes |
| all | true | true | Y | Y | Y | Y | yes |
| new | false | false | Y† | Y | — | — | — |
| verbose | false | false | Y‡ | Y | — | — | — |

\* Post-hoc prepend lives in `_handle_message_with_agent` and is independent of progress queue.  
† `new` still suppresses repeat **started** for same tool; **completed always shown**.  
‡ verbose includes args JSON on started (pre-existing).

Evidence: `tests/gateway/test_run_progress_topics.py::test_config_matrix_gating` + `test_tool_progress_off_suppresses_all_progress_surfaces` — **19/19 progress file tests pass**.

## Default behavior change (explicit)

**Before C v1:** default `tool_progress=all` showed only `tool.started` lines.  
**After C v1:** same default also shows `tool.completed` (`✅`/`❌` + duration).

| Question | Answer |
|---|---|
| Silent default flip of a config key? | **No** — no key default value changed |
| User-visible change at default settings? | **Yes** — roughly **2× progress lines** per tool |
| Backward-compatible opt-out? | **Yes** — `display.tool_progress: off` or `new` (started quieter; completed still on) |
| Breaking API? | No |
| Approval required to ship? | Documented; product may choose `new` as softer default later — **not changed here** |

### Alternatives considered (no silent change)

1. Keep completed only in `verbose` — rejects product C v1 intent.  
2. New flag `display.tool_completed` — adds surface area; deferred.  
3. Ship completed under existing `all` with docs — **chosen**.

## Volume guidance

| Mode | Typical progress lines per tool |
|---|---|
| off | 0 |
| new | 1 started (on change) + 1 completed |
| all | 1 started + 1 completed (+ optional preparing/💭) |
| verbose | 1 verbose started + 1 completed |

Edit throttle remains **1.5s** for progress (`send_progress_messages`); stream **0.3s** separate.

## WEBHOOK platform

Unchanged: `tool_progress_enabled = False` when `Platform.WEBHOOK` (no edit support).
