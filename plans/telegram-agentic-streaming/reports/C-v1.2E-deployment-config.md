# C v1.2E — Deployment Configuration

## Supported keys (actual implementation)

```yaml
display:
  tool_progress: all     # off | new | all | verbose   default: all
  show_reasoning: false  # bool                         default: false
  tool_preview_length: 0 # optional int; 0 → gateway 40-char default for started previews
  tool_progress_command: false  # enables /verbose cycle if true

streaming:
  enabled: false         # bool                         default: false
  transport: edit        # edit | off
  edit_interval: 0.3
  buffer_threshold: 40
  cursor: " ▉"
```

Env fallback: `HERMES_TOOL_PROGRESS_MODE`.

## Recommended Telegram validation config (do not auto-apply)

```yaml
display:
  tool_progress: all
  show_reasoning: true

streaming:
  enabled: true
```

**Do not modify active user config from this phase.** Operator applies manually after backup.

## Expected Telegram behavior under recommended config

| Event | User sees |
|---|---|
| Model streaming text | Progressive edit draft with cursor |
| Tool arg generation | `⏳ … preparing {tool}…` |
| Tool start | emoji + name + preview |
| Tool complete | `✅ tool · 1.2s` or `❌ tool · 0.4s` |
| Reasoning deltas | throttled `💭` tails (1.5s) + force flush |
| Final answer | stream already_sent or normal send; **post-hoc** reasoning block may also prepend if last_reasoning present |

## Message volume (approx)

Per tool under `all` + streaming + show_reasoning:

- 0–1 preparing  
- 1 started  
- 1 completed  
- 0–N 💭 (≈ turn_duration/1.5)  
- stream edits separate  

Under default production (`all`, streaming off, show_reasoning off): **started + completed only** (~2× pre-C v1).

## Other platforms

With C v1.2 isolation: Discord/Slack/etc. keep **pre-C v1 started-only** chat progress when tool_progress on. No completed/tool_gen/live 💭.

Streaming drafts (if `streaming.enabled`) remain available on platforms that support edit transport — **pre-existing**, not part of agentic isolation scope.

## Disable / restore previous behavior

| Goal | Config |
|---|---|
| Disable all chat progress | `display.tool_progress: off` |
| Quieter started (still TG completed) | `display.tool_progress: new` |
| Disable live 💭 only | `display.show_reasoning: false` (post-hoc also off) |
| Disable preparing + drafts | `streaming.enabled: false` |
| Full pre-C v1 agentic surfaces off for TG | ship without this build **or** keep gates false + accept started-only by reverting code |
| Restore pre-C v1 code behavior | revert `gateway/run.py` to pre-C v1; restart gateway |

## Backup / rollback procedure (operator)

1. **Backup config** (preserve unrelated keys):

```bash
cp ~/.hermes/config.yaml ~/.hermes/config.yaml.bak.$(date +%Y%m%d%H%M%S)
# or profile path via display_hermes_home
```

2. **Backup code** via git commit/tag before deploy (preferred) or:

```bash
git stash push -m cv12-backup -- gateway/run.py tests/gateway/test_run_progress_topics.py
```

3. **Deploy** new `gateway/run.py`.  
4. **Restart gateway** (operator-owned).  
5. **Smoke** using C-v1.2F checklist.  
6. **Rollback:** restore previous binary/commit of `gateway/run.py`, restart gateway; restore `config.yaml` from `.bak` only if operator changed it. No DB migration.

## Reasoning duplication limitation

When `show_reasoning: true`, users may see both live 💭 snippets and a final fenced reasoning block. Documented; not suppressed in this release.
