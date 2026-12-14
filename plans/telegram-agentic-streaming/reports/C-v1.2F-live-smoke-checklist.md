# C v1.2F — Live Smoke-Test Checklist (PREPARE ONLY)

**Do not execute in this phase.** No live Telegram messages. No gateway restart from the agent.

Use after deploy approval. Prefer a **non-production bot/profile** if available.

## Preconditions

- [ ] C v1.2 code deployed and gateway restarted by operator  
- [ ] Config backup taken (`config.yaml.bak.*`)  
- [ ] Telegram bot connected; authorized user  
- [ ] Recommended validation config applied **only if operator chooses**:

```yaml
display:
  tool_progress: all
  show_reasoning: true
streaming:
  enabled: true
```

- [ ] Note provider under test (for reasoning capability)  
- [ ] Record start time / session link  

## Test 1 — Text streaming

**Prompt:** short answer only, e.g. “Reply with exactly: hello world”

| Check | Pass? | Notes |
|---|---|---|
| Incremental text / draft appears (if streaming on) | | |
| Final response complete | | |
| No duplicate final blob | | |

## Test 2 — Sequential tool execution (read-only)

**Prompt:** “Using CodeGraph if available, find the definition of `GatewayStreamConsumer` and summarize in 2 sentences. Read-only.”

| Check | Pass? | Notes |
|---|---|---|
| Preparing line (if streaming on) | | |
| Tool started line | | |
| ✅/❌ completion + duration | | |
| Assistant continues after tools | | |

## Test 3 — Multiple tool invocations

**Prompt:** “Read-only: list 3 symbols related to stream_delta_callback and open their files. Do not modify anything.”

| Check | Pass? | Notes |
|---|---|---|
| Multiple started/completed accurate | | |
| Same tool twice handled | | |
| No duplicate tool execution / loops | | |

## Test 4 — Controlled tool failure

**Prompt:** “Try to read the non-existent file `/tmp/hermes-cv12-does-not-exist-xyz` and report the error.”

| Check | Pass? | Notes |
|---|---|---|
| Failure not shown as bare success if detect_tool_failure fires | | |
| Agent continues / explains | | |
| Heuristic limitation observed? | | |

## Test 5 — Reasoning streaming

**Requires reasoning-capable model + show_reasoning true.**

**Prompt:** multi-step soft reasoning task without tools if possible.

| Check | Pass? | Notes |
|---|---|---|
| 💭 snippets appear | | |
| Updates feel throttled (~≥1s) | | |
| Final fragment present | | |
| No encrypted/garbage blobs | | |
| Post-hoc block also present? (document) | | |

## Test 6 — Sustained agentic execution

**Prompt:** longer read-only repo investigation (5–10 tool calls).

| Metric | Value |
|---|---|
| Messages created | |
| Message edits (approx) | |
| Edit frequency feel | |
| Flood-control / retry-after errors | |
| Time to first progress | |
| Final response delivered | |
| Gateway log errors | |

## Test 7 — Cancellation

Start a long harmless task; send **Stop** / `/stop` / new interrupting message per platform behavior.

| Check | Pass? | Notes |
|---|---|---|
| Progress stops | | |
| No long stale edits after stop | | |
| Session accepts next message | | |

## Test 8 — Concurrent chats (recommended)

Two chats/topics simultaneous short tasks.

| Check | Pass? | Notes |
|---|---|---|
| Progress not crossed | | |
| Final answers correct per chat | | |

## Test 9 — Non-Telegram control (if those platforms enabled)

One Discord/Slack message with tools.

| Check | Pass? | Notes |
|---|---|---|
| started progress may appear | | |
| **No** ✅/❌ completed / preparing / 💭 | | |

## Sign-off

| Role | Name | Date | Result |
|---|---|---|---|
| Operator | | | PASS / FAIL |
| Issues filed | | | |

On FAIL: execute rollback in C-v1.2E; do not expand scope mid-smoke.
