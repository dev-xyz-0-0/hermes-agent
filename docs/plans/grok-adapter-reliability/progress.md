# P0.5 Grok streaming reliability

- [x] Trace both xAI routes through provider selection, Responses preflight, watchdog and recovery.
- [x] Reproduce the P0.4 idle failure and verify the corrected replay.
- [x] Coordinate HTTP, first progress, idle, attempt and recovery deadlines.
- [x] Exercise cancellation, diagnostics, tool safety and provider isolation offline.
- [x] Finish the repository regression run and classify failures.
- [x] Port to main at 896c16a, including the deployed adapter changes from 7cc715156f.

## Baseline and reproduction

The unmodified main branch at 896c16a includes the original P0.4 adapter and its 31 reliability tests. The new incident test failed there in agent/streaming.py at line 643.

Run the following from the repository with the virtual environment activated and a temporary HOME.

```sh
python -m pytest -n0 -q tests/run_agent/test_grok_stream_recovery.py::test_incident_pause
```

The test drives xai-oauth through codex_responses with no stream overrides, a 97,506-token estimate, a reasoning fragment at +6 seconds, then 129 seconds of silence. The original watchdog raised ModelStreamTimeout with reason "stream idle deadline". The same test completes in one request after the fix. The clock jumps over the deadline, so the baseline measures the full simulated gap, not the exact instant a continuously polling watchdog would trip.

## Timeout policy

Both xai and xai-oauth resolve each field independently. Valid `HERMES_XAI_STREAM_<FIELD>_TIMEOUT` values take precedence over `HERMES_STREAM_<FIELD>_TIMEOUT`, then the provider default applies. Values are finite positive seconds, including fractions. Invalid values produce a warning and fall through. Other providers ignore xAI variables.

| Field | xAI seconds | Existing global defaults in seconds |
| --- | ---: | ---: |
| FIRST | 180 | 120 |
| STALE | 300 | 90 |
| READ | 300 | 60 |
| TOTAL | 900 | 300 |
| RECOVERY | 1200 | 600 |

READ is applied on the xAI SDK request, overriding the client default. Other transports retain their existing read behavior. The first applicable limit wins. Explicit shorter limits can still shorten a request. TOTAL bounds each attempt and RECOVERY starts before the first attempt and includes cancellation and retry. A primary using 900 seconds leaves at most 300 seconds for recovery.

## Safety and operations

The xAI conversation path sends one streamed create request per attempt with SDK retries disabled and store=false. There is no retrieval dependency. Empty reasoning and recently repeated fragments do not reset idle progress. A hard deadline still applies to novel events. The watchdog keeps HTTP request IDs separate from response IDs in logs and gateway full status.

One retry is allowed before answer text appears. Recovery suppresses repeated reasoning display. A cancelled worker cannot deliver later events to the next attempt. Partial answer text is retained in conversation history and stops retry. Missing tool results also stop retry. With saved tool results, recovery requests a text answer and rejects further tool calls even if the provider ignores tool_choice. A task needing additional tools can require a follow-up turn.

Check for explicit timeout overrides before rollout. Watch model_stream and model_recovery by session, provider, attempt, timeout owner and both IDs. A retry can incur another inference charge. No live provider verification or gateway restart was performed.

## Verification

The tests use a virtual clock, scripted provider events and an in-memory HTTP transport with the installed OpenAI SDK. Original failures and recovery failures retain the separate classifications used by the checkpoint runtime.

- 306 targeted tests passed, including the original 31 Grok cases and 21 new cases.
- The full offline regression run with four workers grouped by file had 11,957 passes, 109 skips, one expected failure and nine failures. All nine failures reproduced in a clean archive of 896c16a. Five involve local transcription, three involve home directory expectations and one involves model slug selection.
- Ruff checks passed for the adapter, streaming module and new tests. The staged diff passed the Git whitespace check.
