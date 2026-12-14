# C v1.1F — Security Review

**Class:** VERIFIED BY SOURCE

## Newly forwarded content

| Content | Origin | Trust | Mitigation |
|---|---|---|---|
| Tool name on complete/gen | model tool call | model-chosen | name only; `_` internal filtered |
| Duration | local wall clock | trusted | numeric format only |
| is_error mark | local heuristic | trusted | ✅/❌ only |
| tool_gen line | tool name | model-chosen | no args |
| Live reasoning snippets | model CoT text | **untrusted** | throttle, 120-char tail, gate show_reasoning, no new persistence |
| tool.started verbose args | model args | **untrusted** | **pre-existing** verbose mode only |

## Secrets / credentials

| Risk | C v1 introduces? |
|---|---|
| API keys / Bearer in progress | No — not in payloads |
| Env dumps | No |
| Private keys / seeds | No new path; verbose args pre-existing risk |
| Raw MCP payloads on complete | No — name/duration/error only |
| Encrypted reasoning | Not forwarded |
| Persist raw reasoning/args for this feature | **No** — progress messages only ephemeral chat |

Log redaction (`agent/redact.py`) unchanged; still does not redact user-visible chat by default (**pre-existing**).

## Injection / formatting

Untrusted model text (reasoning tails, tool names, pre-existing previews) enters `adapter.send` / `edit_message`.

Telegram path:

1. `format_message` → MarkdownV2  
2. On parse failure → plain text retry (pre-existing)

Progress lines themselves use fixed trusted prefixes (`✅`, `❌`, `⏳`, `💭`) + limited dynamic tails. A hostile model could still attempt Markdown metacharacters in tool names or reasoning tails; **fallback plain text** prevents hard failure. Not a new escalation vs started previews.

No claim that untrusted text is HTML-sanitized beyond existing adapter behavior.

## Synthetic secrets

No real credentials used in tests. Fixtures use `"fake"` api_key strings and mocked adapters.

## Authorization surfaces

Approvals / clarify / TELEGRAM_APPROVAL_USERS **untouched**. C v1 does not add callbacks that bypass them.

## Recommendations (non-blocking)

1. Prefer `tool_progress: new` or `all` without `verbose` in production messaging.  
2. Keep `show_reasoning` opt-in (already default false).  
3. Future: optional redaction pass on progress text (out of scope).

## Verdict

**No critical security regression** introduced. Main residual risks are pre-existing verbose args exposure and untrusted model text in chat — gated and volume-limited for new reasoning path.
