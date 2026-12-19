# P0.7 compression recovery incident

Session `20261219_220855_c887a1d4` entered Grok preflight with 121,416 estimated tokens. The 120,000-token cap correctly triggered compression. The existing 90% ratio gave a 108,000-token recovery target.

The reported summary request failed after about 324 ms. Its underlying exception remains unidentified. The old deferred path re-raised without recording the type or provider status. The classifier returned `unknown`. The elapsed time alone cannot establish a timeout, authentication failure or provider outage.

## Confirmed control-flow defects

1. A confirmed stall could select a fallback, but an ordinary exception bypassed route selection. Unknown errors reached failure finalization immediately. HTTP 503 also mapped to overload and a 504 gateway timeout could look like a generic transport timeout.
2. Finalization set the outcome and cooldown but left the primary running and the diagnostic fence active. It did not retire the generation. The ordinary return path cleared the external control, but generation-based writes and the last commit check lacked a terminal-state guard.
3. The old post-compression estimate omitted ephemeral injections, prefill and serialization costs. The compressor wrote its iterative summary before computing budget validity. This was a separate exposure on recovery, not the trigger for the failed primary.

## Offline reproduction

On `2cd6e57`, the new incident test supplied the reported estimate and cap, synthetic messages, an unknown exception and an independent configured backup. The real coordinator called the summary function once instead of twice. The no-route test observed `running` and `active` after the transcript was returned unchanged. Both failed before the fix and passed afterward. These tests reproduce the recovery decision and lifecycle. They do not reconstruct the missing provider exception or the original conversation.
