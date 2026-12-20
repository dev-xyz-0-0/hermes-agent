# P0.9 implementation report

## Routing and authentication

The summary worker uses the existing provider registry and adapters. A concrete provider retains its identity with an endpoint at the same override level. A bare endpoint selects custom routing. Explicit arguments take priority over task environment settings, auxiliary configuration and legacy compression defaults. A URL override cannot inherit an unrelated key from a lower configuration level.

The primary uses an attempt-owned client to pick up current credentials. The worker records the effective auto-selected provider. Candidate selection resolves the fallback client once and transfers it through the request-local pin. The worker consumes that client without another provider lookup. Ordinary model failover shares endpoint validation, while its chain index and transport state stay separate from compression.

A registered endpoint hint must match the resolved endpoint after trailing slash normalization or the existing provider transport rewrite. A custom remote endpoint requires paired credentials. For an unauthenticated local endpoint the SDK receives a placeholder. OAuth uses existing provider credential resolution. Explicit credentials cannot replace a managed OAuth route.

## Selection and limits

Both a legacy fallback mapping and an ordered list are accepted. Check credentials, route independence and locally available metadata before choosing a route. Prefer a different provider and endpoint, then an eligible same-provider route with independent credentials. Unknown metadata is allowed so private models can still run. This is a preflight estimate, not a provider guarantee.

One recovery permit covers overflow recovery, stall recovery and summary failure. After an attempted fallback fails the transaction stops. Ineligible candidates do not spend the permit. Monitored compression disables SDK retries where supported and suppresses hidden payment fallback. Existing bounded same-route parameter and streaming compatibility corrections remain. The limit counts logical attempts, not HTTP frames or parameter corrections.

## State and diagnostics

A bounded process-local registry tracks up to 4,096 failed routes with monotonic 600-second expiry. Scope includes session, provider, endpoint, model and an opaque credential generation computed with a random process secret. Only the current generation can record results. No plaintext key or client is retained in this registry. Separate processes and restarts do not share cooldown state. Standalone compressors without a session ID use an instance-local scope.

Denied, overloaded and unavailable routes can be skipped while independent routes remain eligible. Manual compression can bypass the cooldown. Successful commit clears the successful route and transaction failure state. The failed primary remains suppressed. Other failure modes keep the existing compressor cooldown.

Logs distinguish the effective provider, model, auth type, transport, duration, HTTP status and sanitized failure detail for each attempt. Candidate skips include list index and reason. A generated summary is provisional until the rebuilt request passes the existing budget and fence checks. No threshold, model cap, protected-tail or memory policy changed.

## Configuration example

Use the registered DeepSeek endpoint with its provider key supplied through the runtime credential store or DEEPSEEK_API_KEY. Include other routes only if they are approved for the transcript.

```yaml
fallback_providers:
  - provider: deepseek
    model: deepseek-flash
    base_url: https://api.deepseek.com/v1
  - provider: openai-codex
    model: gpt-6.2-sol
```

Existing agents receive a snapshot of their fallback chain. An edited chain must reach the agent before a new route can be selected. The cooldown registry does not reload configuration.
