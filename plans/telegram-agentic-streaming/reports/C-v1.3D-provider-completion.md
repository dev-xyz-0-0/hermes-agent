# C v1.3D — Provider Completion

**Class:** INSUFFICIENT_EVIDENCE for the live turn; VERIFIED structure offline

## Local evidence

- No remote VM journal/session DB access this phase.  
- No `finish_reason` / usage rows for the live Test 3 turn on this workstation.

## How Hermes tracks completion (source)

| Mode | Terminal signal |
|---|---|
| chat_completions stream | finish_reason on choice; mock response returned |
| anthropic stream | final message after stream context |
| codex/responses | `response.completed` / incomplete / failed handling |

`response.completed` missing is an internal Codex recovery path — not tied to Telegram cursor.

## Could output token limit explain incomplete prose?

**Possibly yes** for content ending mid-sentence — **UNVERIFIED** for this incident.

It does **not** explain:

- Trailing `▉` (consumer-owned)  
- Second “continue” reply **also** ending with cursor  

Those require finalization/suppress path failure independent of provider length.

## Config / model

Active remote provider/model **not recorded** without live config pull. Do not change max_tokens as speculative fix.

## Verdict for incident classification stack

| Layer | Classification |
|---|---|
| Cursor sticky | FINALIZATION_RACE / STREAM_CONSUMER_TRUNCATED — **confirmed** |
| Missing prose after cut | May be STREAM_CONSUMER_TRUNCATED (undrained queue) and/or PROVIDER_OUTPUT_TRUNCATED — **insufficient remote evidence** |
