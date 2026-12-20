# P0.9 incident analysis

The 20 December 2026 report for session `20261220_141609_364bfe` describes 82 messages, an estimated 120,826 input tokens, a 120,000-token Grok cap and a 108,000-token recovery target. Preflight correctly requested compression.

## Primary

At 16:01:50 SGT the Grok summary request failed with HTTP 403. This establishes access denial. The report does not establish whether the cause was account access, endpoint policy, billing or another provider restriction. Check the provider request records and the authenticated account separately.

## Fallback

Selection obtained a DeepSeek client. The worker pinned a dictionary of configuration hints, then resolved them again. The task resolver treated a supplied endpoint as a request for the custom provider. The custom client could then pick up an unrelated OpenAI key or an unauthenticated placeholder. DeepSeek rejected that request with HTTP 401.

On revision `3b82784` the offline replay configured a synthetic DeepSeek key, omitted the OpenAI key and intercepted the SDK requests with HTTPX. The first request received 403. The second targeted the correct DeepSeek host and model but carried the local placeholder. The mock returned 401. The expected provider-credential assertion failed.

## Second report

A new compressor had no memory of the earlier failure. The 16:05:31 report shows no fallback attempt. The historical logs cannot distinguish a missing chain, rejected candidates, configuration changes or resolution errors. P0.9 records candidate indices and skip reasons for future incidents.

## Boundaries

Recovery can select an eligible alternative for summary generation. It cannot repair an account denial or guarantee the next main inference request will be authorized. No production logs, tokens or endpoints were accessed during this reproduction.
