# P0.7 implementation report

## Source changes

| Area | Behavior |
| --- | --- |
| F1 · Deferred logging | `agent/context_compressor.py` logs the exception class, failure class, HTTP status and standard reason, source function and line, and deferred flag. It re-raises the original object. Raw exception text, request bodies, URLs, credentials and traceback locals are excluded. |
| F2 · Classification | Explicit HTTP status on the exception or response takes precedence. HTTP 502, 503, 504 and gateway or unavailable messages map to `provider_unavailable` before generic timeouts. Authentication and quota include 401, 402 and 403. HTTP 429 and too many requests map to `overload`. Existing validation, network, overflow and unknown categories remain available. |
| F3 · Ownership | Failure retires the generation and marks the primary and fence failed under one lock. Cancellation revokes ownership. Immediately before commit the compressor checks the active generation, fence and caller control. Late workers cannot replace the iterative summary. |
| F4 · Recovery | Ordinary errors, including unknown, empty and truncated output, share the existing stalled-request recovery permit. The worker uses the existing single-use route pin. Cooldown skips provider work. Context overflow spends the same permit on the original route. |

The auxiliary client exposes the resolved client only to the attempt-local progress object so the selector can compare known credentials and endpoints. Selection favors an independent available provider, skips a known reused key and tries no more than one fallback inference. A pinned unavailable route cannot silently switch to auto. Monitored compression owns payment recovery, while direct auxiliary calls retain their existing payment behavior. This bounds logical summary attempts. SDK transport behavior and optional-parameter negotiation remain separate.

The rebuilt estimate includes sanitized message history and every overhead value supplied by the caller, covering system prompt, tools, ephemeral injections, prefill and serialization. With an explicit recovery budget, a recovered candidate must be strictly below the recovery target. The primary path retains its two-pass planning behavior and provider limit. Successful recovery commits once and clears the failure and cooldown. The primary status still records the earlier failure or stall. Failed recovery preserves the original list, previous summary and count.

## Operational limits

- A fallback must already be configured and usable. Provider aliases or opaque credential wrappers can hide shared infrastructure. When an independent route is unavailable a different model on the same service may still share its outage.
- A second summary call may add latency and cost and sends the selected turns to another configured provider. Verify data handling and routing before rollout.
- Estimates remain approximate. The compressor cannot account for content added after it returns. The existing caller rebuilds and checks the outgoing request. No cap, threshold, streaming behavior or holographic memory code was changed.
- The original exception is unknown. Production routing, provider availability and actual token usage require an approved validation window.

See [test results](test-results.md) and the [production checklist](production-validation-checklist.md).

## Regression follow-up

The file write guard now protects both the default Hermes `.env` and the current profile's `.env`, including after a profile switch. The other eight failures came from test dependencies on the host. Transcription tests now supply a mock for the optional Whisper import and isolate the model cache. Gateway and Tirith tests use controlled home directories. Model routing tests cover both the absence and presence of Copilot credentials. The full rerun also exposed a local terminal test that reached Modal. Setting TERMINAL_ENV directly exercises the actual configuration reader for both the registry and the terminal module. No live model or speech inference was used.

## Release decision

**GO for a controlled canary after approval. NO-GO for unrestricted production deployment today.** The incident replay, recovery safety and budget checks pass offline. All nine baseline failures pass on rerun. The availability and independence of the actual backup route and the final provider-visible request size after prompt rebuilding have not been verified in production. Confirm these with the checklist before wider rollout.
