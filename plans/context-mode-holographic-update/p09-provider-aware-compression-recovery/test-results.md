# P0.9 offline validation

Base revision `3b82784`. The original implementation failed the new SDK-boundary replay. The corrected replay used the configured DeepSeek credential and passed the original commit and budget assertions. All provider services were simulated.

| Stage | Result |
|---|---|
| Baseline reproduction | Expected failure, primary 403 then fallback 401 |
| First full suite | 12,104 passed, 109 skipped, 1 expected failure |
| Expanded targeted checks | 368 passed |
| Final full suite | 12,115 passed, 109 skipped, 1 expected failure, 1 browser failure |
| Isolated browser module rerun | 5 passed |

The scopes overlap. All runs used temporary HOME and HERMES_HOME, local terminal mode, and HTTP proxies set to a closed loopback port. The normal pytest configuration excludes external integration tests. Full validation uses local sockets for asyncio and pytest workers.

The payment fallback test now supplies the mock client at selection time. Its assertions still require one primary call, one fallback call and no hidden payment failover. A mid-development regression in ordinary OpenAI failover changed the configured label from openai to openai-api. Retaining the original runtime label fixed the existing compressor state assertion.

Ruff passed on the changed agent modules and test modules. The existing run_agent.py file has 55 findings on both the base and final versions with no additional code/message pairs. Git whitespace validation passed.

## Reproduction

```bash
source venv/bin/activate
export HOME="$(mktemp -d)" HERMES_HOME="$(mktemp -d)" TERMINAL_ENV=local
export HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1
export ALL_PROXY=http://127.0.0.1:1 NO_PROXY=localhost,127.0.0.1
python -m pytest -q -n0 tests/agent/test_{p09_provider_recovery,p07_compression_recovery,compression_fallback,context_compressor,auxiliary*}.py tests/run_agent/test_{p08_core_compression,provider_fallback,fallback*,compressor_fallback_update}.py
python -m pytest -q -n4 --dist=loadfile --basetemp="$(mktemp -d)" tests/
```

## Final evidence

The final JUnit report includes 51 passing P0.9 cases, 37 passing P0.7 cases, 1,071 agent-loop passes with 5 skips and 2,375 gateway passes with 19 skips. No failure occurred in those groups.

The replay supplied a 120,826-token preflight estimate for 82 synthetic messages. The worker received a mocked primary 403, authenticated to the DeepSeek mock, then committed 24 messages with a 34,221-token rebuilt estimate against the 108,000 target. The mock supplied a short deterministic summary. These figures are test measurements and do not predict production summary size.

The sole failure in the final full run was `TestHiddenTabClearedOnNamespaceSwitch.test_entities_tab_dom_is_cleared_even_when_hidden_at_switch_time`. The viewer's namespace picker was empty after a fixed 1.5-second page wait. The helper indexed an empty list before the test could exercise its switch assertion. The same test passed in the first full run. Repeating the entire unmodified browser module in isolation passed all five cases. Timing sensitivity is plausible, but the cause has not been established.

```bash
python -m pytest -q -n4 --dist=loadfile --basetemp="$(mktemp -d)" tests/plugins/memory/test_holographic_viewer_browser_cdp.py
```
