# C v1.1H — Release Readiness

## Decision: **CONDITIONAL GO**

Ship C v1 + C v1.1 offline-hardened gateway progress enhancements **after** operator acknowledges default UX volume change and completes a short live smoke (no automated live tests in this phase).

Not **full GO** only because: no live Telegram flood soak; default doubles progress lines under `tool_progress=all`.

Not **NO-GO**: defects found were fixed; gateway + agent offline suites green; no event bus; recovery untouched.

---

## Exact supported configuration

```yaml
display:
  tool_progress: all   # off | new | all | verbose  (default all)
  show_reasoning: false  # set true for live 💭 + post-hoc block

streaming:
  enabled: false       # set true for token drafts + ⏳ preparing …
  transport: edit
  edit_interval: 0.3
  buffer_threshold: 40
```

### Gating summary

| Surface | Requires |
|---|---|
| tool.started | tool_progress ≠ off |
| tool.completed ✅/❌ | tool_progress ≠ off |
| ⏳ preparing | tool_progress ≠ off **and** streaming.enabled |
| live 💭 | tool_progress ≠ off **and** show_reasoning |
| post-hoc reasoning block | show_reasoning (progress optional) |
| token drafts | streaming.enabled |

---

## Default behavior change

Users on default `tool_progress: all` will see **completion lines** they did not see before. Opt out: `off` or quieter `new` (completed still shown).

---

## User-facing behavior

1. Progress bubble gains `✅ tool · 1.2s` / `❌ tool · 0.4s` after each tool.  
2. With streaming on: `⏳ preparing {tool}…` when model starts tool-arg generation (CC/Anthropic; Codex often silent until start).  
3. With show_reasoning on: intermittent `💭 …` tails + existing final reasoning block.  
4. Approvals, clarify, /stop, topics: unchanged.

---

## Provider limitations

- Live reasoning only if provider emits text deltas Hermes already parses.  
- Codex: weak/no tool_gen mid-stream.  
- `is_error` is heuristic (JSON success/error, terminal exit codes, `Error` prefix) — may mislabel domain-level soft failures.  
- Live provider behavior **UNVERIFIED** in this phase.

---

## Telegram / gateway limitations

- Shared gateway path → Discord/Slack/etc. inherit same progress text.  
- Progress edit throttle 1.5s; flood disables further edits.  
- Pathological tool storms: unbounded progress line list (pre-existing pattern amplified).  
- Live 💭 needs tool_progress on.  
- Live + post-hoc reasoning can both show.

---

## Known risks

| Risk | Severity | Mitigation |
|---|---|---|
| More Telegram edits under default all | Med | throttle; docs; optional `new` |
| Model text in 💭 / names | Low–med | opt-in reasoning; MD fallback |
| Heuristic false ✅ | Low | documented |
| No live soak | Med | smoke checklist below |

---

## Deployment instructions

1. Deploy build containing C v1.1 `gateway/run.py` + tests.  
2. **Do not** require config migration.  
3. Restart gateway process to load code (operator-owned; not done in this audit).  
4. Optional recommended messaging config:

```yaml
display:
  tool_progress: all   # or "new" if quieter preferred
  show_reasoning: false
streaming:
  enabled: false       # enable per-deployment preference
```

5. Confirm `display.tool_progress_command` if operators want `/verbose` cycling.

---

## Rollback

1. Revert `gateway/run.py` (and tests if desired) to pre-C v1.  
2. Restart gateway.  
3. No DB migration to undo.  
4. Config flags remain valid with old code (extra completed lines simply stop).

---

## Recommended live smoke (manual, post-approval)

1. Fresh TG DM, defaults: confirm started + completed lines, final answer.  
2. Multi-tool turn: parallel-looking tools show multiple ✅/❌.  
3. `streaming.enabled: true`: drafts + preparing line (non-Codex).  
4. `show_reasoning: true` on a thinking-capable model: 💭 + post-hoc.  
5. Dangerous command: approval buttons still work; typing pauses.  
6. Clarify tool: buttons still work.  
7. `/stop` mid-run.  
8. Forum topic: progress stays in topic.  
9. Two concurrent chats: no crossed progress.  
10. Rapid tools: no sustained flood lock; final answer still arrives.

---

## Production files for release

| File | Role |
|---|---|
| `gateway/run.py` | C v1 features + C v1.1 harden |
| `tests/gateway/test_run_progress_topics.py` | regression matrix |

Planning artifacts under `plans/telegram-agentic-streaming/` (not required at runtime).

---

## Acceptance criteria checklist

| # | Criterion | Status |
|---|---|---|
| 1 | Existing callback reuse verified | Pass |
| 2 | Config combinations correct | Pass (matrix tests) |
| 3 | Default behavior documented | Pass |
| 4 | Tool lifecycle accurate (within heuristic) | Pass |
| 5 | Reasoning safe + gated | Pass |
| 6 | Telegram updates bounded (throttle+cap) | Pass with residual volume note |
| 7 | Concurrent sessions isolated | Pass (design + gateway suite) |
| 8 | Approval/clarify intact | Pass (suite + no code touch) |
| 9 | Recovery/fallback intact | Pass (no touch + baseline tests) |
| 10 | No new cross-platform regressions | Pass (2381 gateway) |
| 11 | Broader offline tests pass | Pass |
| 12 | Release/rollback documented | Pass |

---

## Stop

No commit, push, config change, or gateway restart performed. Awaiting explicit approval for those actions.
