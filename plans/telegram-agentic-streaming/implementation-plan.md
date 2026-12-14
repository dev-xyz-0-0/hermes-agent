# Implementation Plan — Telegram Agentic Streaming

## Phase 0 (audit) — COMPLETE

| ID | Work | Status |
|---|---|---|
| P0.1–P0.10 | Full architecture audit | Done — Option C recommended |

## C v1 implementation — COMPLETE (approved)

Delivers the former P2-core items without a new event bus:

| Item | Status |
|---|---|
| tool.completed chat lines | Done |
| tool_gen preparing (streaming gate) | Done |
| live reasoning snippets (show_reasoning gate) | Done |
| Segment break coexistence | Pre-existing + preserved |

**Files:** `gateway/run.py`, `tests/gateway/test_run_progress_topics.py`

## C v1.1 hardening — COMPLETE

| ID | Work | Status |
|---|---|---|
| C v1.1A Implementation review | Done |
| C v1.1B Config compatibility matrix | Done |
| C v1.1C Tool lifecycle | Done |
| C v1.1D Reasoning review + flush/cap fixes | Done |
| C v1.1E Message lifecycle | Done |
| C v1.1F Security | Done |
| C v1.1G Regression (gateway 2381 / agent+acp 1216) | Done |
| C v1.1H Release readiness | Done — **CONDITIONAL GO** |

## Remaining optional follow-ups (not started)

### Docs / Option A
- User-facing telegram streaming guide; `/verbose` interaction notes.

### Live smoke
- Operator checklist in `reports/C-v1.1H-release-readiness.md`.

### Possible future polish (features — need new approval)
- Suppress post-hoc reasoning when live snippets already shown.
- Optional `display.tool_completed` flag if default volume is rejected.
- P3 richer lifecycle/recovery cards.

## Explicit non-goals (still)

- Event bus
- Provider parser rewrites
- Compression / recovery policy changes
- Always-on raw tool-arg streaming
