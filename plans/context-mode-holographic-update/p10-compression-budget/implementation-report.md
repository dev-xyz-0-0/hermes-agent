# P0.10 compression budget validation

## Root cause

A caller can know only the transcript size when compression starts. Rebuilding the request adds a system prompt, tools and other input. The old commit check used the smaller of the recovery target and the initial estimate, even when that estimate covered only history. The budget diagnostic repeated the same comparison.

## Reproduction

These are deterministic fixtures. The original full estimate includes 603 history tokens and 52,700 overhead tokens. The candidate callback supplies an independent rebuilt request measurement. A 200,000-token model window at 50% gives a 100,000-token threshold. A 100,000-token input cap and the existing 90% recovery policy give a 90,000-token target.

| Initial input | Old acceptance limit | New initial estimate | New acceptance limit | Candidate | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| History only, overhead known | 603 | 53,303 | 90,000 | 10,298 | Rejected before, committed after |
| Full estimate supplied, overhead known | 53,303 | 53,303 | 90,000 | 10,298 | Committed in both versions |
| History only, overhead unavailable until rebuild | 603 | 603 | 90,000 | 10,298 | Rejected before, committed after |
| History only, overhead known | 603 | 53,303 | 90,000 | 95,000 | Rejected in both versions |

The difference between the two complete estimates is 43,005 tokens. These tests inject rebuilt counts to exercise acceptance. They do not measure savings on a live transcript. A rebuilt request can fit its budget even when the original complete size is unknown.

## Changes

- `agent/context_compressor.py` takes the larger of the reported estimate and rough history plus fixed overhead. A rebuilt request must be strictly below its applicable budget. Comparable local estimates still require progress using `min(budget_limit, display_tokens)`. Standalone two-pass planning retains the existing recovery diagnostic. Rejections log sanitized provider and model labels, request size, budget and acceptance limits.
- `refresh_model_limits()` shares initialization and switch logic. It invalidates pending generations, clears stale caps, usage, request and recovery state, and derives the threshold, tail and summary budgets. It retains the committed summary and compression count.
- `run_agent.py` refreshes limits on live switches and scopes the configured default window to the matching runtime when creating an agent. Custom provider model settings continue through the existing lookup.
- `gateway/run.py` resolves the session runtime for `/compress` using the same override and credential logic as the session.
- `tests/agent/test_p10_compression_budget.py` covers the calculations above, diagnostic logging, transcript preservation, switching and global window isolation. `tests/gateway/test_context_command.py` exercises the default and session-specific command paths.

## Deployment checks

1. In staging, record the global model and window, switch one session from Grok to NVIDIA and run `/compress`. Confirm that the selected model and threshold match the session and the previous Grok cap is absent.
2. Confirm a second session still uses the global model. Check the next request after successful compression for the committed summary and recent turns.
3. Use a controlled over-budget request to verify the rejection fields and preserved transcript. Investigate unexpected rejection counts or stale limits before rollout.

Provider tokenization can differ from local estimates. The existing dispatch validation, recovery permit, cancellation checks and transcript publication remain in place. No production restart or live provider validation was performed.
