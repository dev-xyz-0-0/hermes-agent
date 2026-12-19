<p align="center">
  <img src="assets/banner.png" alt="Hermes Agent" width="100%">
</p>

# fork of Hermes Agent ☤

<p align="center">
  <a href="https://hermes-agent.nousresearch.com/docs/"><img src="https://img.shields.io/badge/Docs-hermes--agent.nousresearch.com-FFD700?style=for-the-badge" alt="Documentation"></a>
  <a href="https://discord.gg/NousResearch"><img src="https://img.shields.io/badge/Discord-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Discord"></a>
  <a href="https://github.com/NousResearch/hermes-agent/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License: MIT"></a>
  <a href="https://nousresearch.com"><img src="https://img.shields.io/badge/Built%20by-Nous%20Research-blueviolet?style=for-the-badge" alt="Built by Nous Research"></a>
</p>

**The self-improving AI agent built by [Nous Research](https://nousresearch.com).** It's the only agent with a built-in learning loop — it creates skills from experience, improves them during use, nudges itself to persist knowledge, searches its own past conversations, and builds a deepening model of who you are across sessions. Run it on a $5 VPS, a GPU cluster, or serverless infrastructure that costs nearly nothing when idle. It's not tied to your laptop — talk to it from Telegram while it works on a cloud VM.

Use any model you want — [Nous Portal](https://portal.nousresearch.com), [OpenRouter](https://openrouter.ai) (200+ models), [z.ai/GLM](https://z.ai), [Kimi/Moonshot](https://platform.moonshot.ai), [MiniMax](https://www.minimax.io), OpenAI, or your own endpoint. Switch with `hermes model` — no code changes, no lock-in.

<table>
<tr><td><b>A real terminal interface</b></td><td>Full TUI with multiline editing, slash-command autocomplete, conversation history, interrupt-and-redirect, and streaming tool output.</td></tr>
<tr><td><b>Lives where you do</b></td><td>Telegram, Discord, Slack, WhatsApp, Signal, and CLI — all from a single gateway process. Voice memo transcription, cross-platform conversation continuity.</td></tr>
<tr><td><b>A closed learning loop</b></td><td>Agent-curated memory with periodic nudges. Autonomous skill creation after complex tasks. Skills self-improve during use. FTS5 session search with LLM summarization for cross-session recall. <a href="https://github.com/plastic-labs/honcho">Honcho</a> dialectic user modeling. Compatible with the <a href="https://agentskills.io">agentskills.io</a> open standard.</td></tr>
<tr><td><b>Scheduled automations</b></td><td>Built-in cron scheduler with delivery to any platform. Daily reports, nightly backups, weekly audits — all in natural language, running unattended.</td></tr>
<tr><td><b>Delegates and parallelizes</b></td><td>Spawn isolated subagents for parallel workstreams. Write Python scripts that call tools via RPC, collapsing multi-step pipelines into zero-context-cost turns.</td></tr>
<tr><td><b>Runs anywhere, not just your laptop</b></td><td>Six terminal backends — local, Docker, SSH, Daytona, Singularity, and Modal. Daytona and Modal offer serverless persistence — your agent's environment hibernates when idle and wakes on demand, costing nearly nothing between sessions. Run it on a $5 VPS or a GPU cluster.</td></tr>
<tr><td><b>Research-ready</b></td><td>Batch trajectory generation, Atropos RL environments, trajectory compression for training the next generation of tool-calling models.</td></tr>
</table>

---

## Quick Install

```bash
curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh | bash
```

Works on Linux, macOS, and WSL2. The installer handles everything — Python, Node.js, dependencies, and the `hermes` command. No prerequisites except git.

> **Windows:** Native Windows is not supported. Please install [WSL2](https://learn.microsoft.com/en-us/windows/wsl/install) and run the command above.

After installation:

```bash
source ~/.bashrc    # reload shell (or: source ~/.zshrc)
hermes              # start chatting!
```

---

## Getting Started

```bash
hermes              # Interactive CLI — start a conversation
hermes model        # Choose your LLM provider and model
hermes tools        # Configure which tools are enabled
hermes config set   # Set individual config values
hermes gateway      # Start the messaging gateway (Telegram, Discord, etc.)
hermes setup        # Run the full setup wizard (configures everything at once)
hermes claw migrate # Migrate from OpenClaw (if coming from OpenClaw)
hermes update       # Update to the latest version
hermes doctor       # Diagnose any issues
```

📖 **[Full documentation →](https://hermes-agent.nousresearch.com/docs/)**

## CLI vs Messaging Quick Reference

Hermes has two entry points: start the terminal UI with `hermes`, or run the gateway and talk to it from Telegram, Discord, Slack, WhatsApp, Signal, or Email. Once you're in a conversation, many slash commands are shared across both interfaces.

| Action | CLI | Messaging platforms |
|---------|-----|---------------------|
| Start chatting | `hermes` | Run `hermes gateway setup` + `hermes gateway start`, then send the bot a message |
| Start fresh conversation | `/new` or `/reset` | `/new` or `/reset` |
| Change model | `/model [provider:model]` | `/model [provider:model]` |
| Set a personality | `/personality [name]` | `/personality [name]` |
| Retry or undo the last turn | `/retry`, `/undo` | `/retry`, `/undo` |
| Compress context / check usage | `/compress`, `/usage`, `/insights [--days N]` | `/compress`, `/usage`, `/insights [days]` |
| Inspect current context | `/context`, `/ctx`, `/context all`, `/context diagnose` | Same commands |
| Browse skills | `/skills` or `/<skill-name>` | `/skills` or `/<skill-name>` |
| Interrupt current work | `Ctrl+C` or send a new message | `/stop` or send a new message |
| Platform-specific status | `/platforms` | `/status`, `/sethome` |

For the full command lists, see the [CLI guide](https://hermes-agent.nousresearch.com/docs/user-guide/cli) and the [Messaging Gateway guide](https://hermes-agent.nousresearch.com/docs/user-guide/messaging).

## Context diagnostics and reliable compression

The interactive CLI and messaging gateway share read-only context diagnostics. Telegram exposes the canonical `/context` command in its command menu; `/ctx` is accepted as an alias when typed. Other gateway platforms support these commands through the shared command dispatcher where slash commands are available.

| Command | Result |
|---------|--------|
| `/context` | Bounded category estimates plus authoritative context occupancy |
| `/ctx` | Alias for `/context` |
| `/context all` | Expanded memory, skill, and toolset estimates |
| `/context diagnose` | Session, measurement, anchor, reset, warning, compression, fallback, cancellation, and memory-attribution state |
| `/compress` | Manually request transactional context compression |

Example output (values are illustrative and contain no session or memory content):

```text
Estimated prompt material by category
■ Base / system: ~8,200 tokens (4.1%)
▣ Built-in tools: ~12,500 tokens (6.2%)
◆ Dynamic recall: ~90 tokens (0.0%)
▨ Conversation: ~31,000 tokens (15.5%)

Authoritative occupancy
Used: 48,500 / 200,000 tokens (24.2% of window)
Source: provider_usage
Compaction pressure: 48.5% (51,500 tokens remaining)
```

The percentages answer different questions:

- **Context-window utilization** is current occupancy divided by the model's full context window.
- **Compaction pressure** is current occupancy divided by Hermes's configured compaction threshold. It can reach 100% while unused model-window capacity remains.
- **Tokens remaining** is headroom before that compaction threshold, not necessarily before the provider's hard context limit.

Category counts are local, bounded estimates derived from already-materialized prompts, tool schemas, transcripts, and memory blocks. They are useful for attribution but may not add up to provider-reported usage. The authoritative occupancy section remains separate and identifies its measurement source:

- `provider_usage` — prompt usage reported for a completed provider request. When tied to an anchor, it describes the exact anchored request boundary.
- `anchored_estimate` — provider usage from a validated transcript-prefix anchor plus a local estimate for messages appended after that boundary.
- `local_estimate` — an estimate from the cached system prompt, supplied transcript, and current tool schemas when validated provider usage is unavailable.
- `unavailable` — Hermes cannot establish a trustworthy current measurement. It does not substitute zero.

Usage anchors include session and model identity, transcript length, and stable prefix fingerprints. A reset, model incompatibility, transcript rewrite, truncation, or compaction invalidates an incompatible anchor. After a gateway restart, a persisted anchor is used only if these checks pass; without a live agent, cached prompt and tool attribution can remain unavailable.

### Holographic memory attribution

When Holographic memory is active, diagnostics can estimate two distinct inputs without performing retrieval:

- **Static memory** comes from a frozen, already-materialized system-prompt boundary.
- **Dynamic recall** comes from the existing fenced memory block injected into the current turn. Repeated model calls in one tool loop reuse the same measurement instead of accumulating it.

`available` means a session-owned materialized measurement exists; an available zero means recall ran but injected no block. `unavailable` means no safe boundary or current in-memory measurement exists, including after a gateway restart where component boundaries were not persisted. `disabled` means the live agent establishes that Holographic is not enabled. These token estimates measure prompt overhead, not the number of stored facts.

`/context` and `/context diagnose` never initialize memory, search a database, or increment retrieval counters. They render only bounded token estimates and non-sensitive provenance. Recalled facts, prompts, credentials, namespaces, authenticated URLs, and storage paths are not displayed.

### Compression safety and fallback

Compression is transactional: Hermes commits a rewritten transcript only after receiving a valid summary and rechecking session, generation, cancellation, and commit-fence ownership. Authentication, quota, network, timeout, overload, cooldown, unknown, empty-output, and provider-confirmed truncation failures preserve the original transcript. A short but otherwise complete summary is valid.

Terminal summary failures start a session-local 10-minute cooldown. Automatic compression respects it; an explicit `/compress` may bypass it for one logical manual attempt. `/compress` is rejected when another agent already owns that gateway session's busy slot. `/stop` targets the currently published compression attempt, while `/new` and `/reset` invalidate old attempts so late results cannot rewrite a new session.

For auxiliary adapters that report useful streaming progress, an inactivity watchdog resets only on actual model output—not keepalives or empty transport events. A confirmed primary stall can use the first eligible configured fallback route once. This changes only the auxiliary summary route, never the main conversation model. Each logical compression permits at most two summary attempts: the primary plus either one provider-overflow recovery or one stalled-summary fallback, never both. Auxiliary-client parameter recovery or payment fallback may still create more than one physical HTTP request inside a logical attempt.

Buffered Codex and Anthropic auxiliary adapters do not currently expose token-level progress, so Hermes uses their bounded overall request timeout and does not claim progress-aware stall detection for them. `/context diagnose` reports the primary attempt, stall detection, fallback route (provider/model only), logical attempt count, fence/cancellation state, final outcome, and whether the transcript was preserved or committed.

Configure the compression inactivity deadline in `config.yaml`:

```yaml
auxiliary:
  compression:
    stall_timeout: 30
```

Or override it for the process:

```bash
HERMES_COMPRESSION_STALL_TIMEOUT=30
```

Values are seconds. A valid environment value takes precedence over `auxiliary.compression.stall_timeout`; an invalid environment value falls through to configuration. Values below `0.01` are clamped to `0.01`, and there is no separate configured maximum. If neither setting is present, the inactivity deadline is the smaller of 30 seconds and `auxiliary.compression.timeout` (120 seconds by default). The overall provider request timeout remains independent and can end a request before a longer inactivity deadline.

### Troubleshooting context and compression

| Symptom | Expected behavior and checks |
|---------|------------------------------|
| `/context` reports unavailable usage | Expected before a measured request, when no live agent exists, or when persisted provenance cannot be validated. Send a normal turn and inspect `Source`; do not interpret unavailable as zero. |
| High compaction pressure appears after `/new` | First confirm the session shown by `/context diagnose`. A fresh session can genuinely be large because of its system prompt and tool schemas. A queued warning owned by the prior session is dropped rather than delivered as current. |
| Holographic attribution is unavailable | Expected before recall is materialized or after restart when prompt component boundaries are unavailable. Verify Holographic is enabled and send a normal turn; diagnostics intentionally do not trigger retrieval. |
| Compression fails or enters cooldown | The transcript is preserved. Use `/context diagnose` for the classified failure and cooldown. Fix provider credentials, quota, or connectivity before retrying; manual `/compress` receives only one cooldown bypass. |
| Compression fallback is not triggered | Fallback is only for a confirmed progress stall, not ordinary authentication/authorization failures or providers without progress reporting. It also requires an eligible route different from the unhealthy primary and an unused second logical-attempt permit. |
| `/compress` says another agent is active | The session busy slot already has an owner. Wait for it, use `/stop` if appropriate, then retry; Hermes does not overwrite the active owner. |
| Diagnosis says a stale warning was dropped | This is expected protection: the warning belonged to a session replaced by `/new` or `/reset` and was rejected before delivery. |

---

## Documentation

All documentation lives at **[hermes-agent.nousresearch.com/docs](https://hermes-agent.nousresearch.com/docs/)**:

| Section | What's Covered |
|---------|---------------|
| [Quickstart](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart) | Install → setup → first conversation in 2 minutes |
| [CLI Usage](https://hermes-agent.nousresearch.com/docs/user-guide/cli) | Commands, keybindings, personalities, sessions |
| [Configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration) | Config file, providers, models, all options |
| [Messaging Gateway](https://hermes-agent.nousresearch.com/docs/user-guide/messaging) | Telegram, Discord, Slack, WhatsApp, Signal, Home Assistant |
| [Security](https://hermes-agent.nousresearch.com/docs/user-guide/security) | Command approval, DM pairing, container isolation |
| [Tools & Toolsets](https://hermes-agent.nousresearch.com/docs/user-guide/features/tools) | 40+ tools, toolset system, terminal backends |
| [Skills System](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills) | Procedural memory, Skills Hub, creating skills |
| [Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) | Persistent memory, user profiles, best practices |
| [MCP Integration](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp) | Connect any MCP server for extended capabilities |
| [Cron Scheduling](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron) | Scheduled tasks with platform delivery |
| [Context Files](https://hermes-agent.nousresearch.com/docs/user-guide/features/context-files) | Project context that shapes every conversation |
| [Architecture](https://hermes-agent.nousresearch.com/docs/developer-guide/architecture) | Project structure, agent loop, key classes |
| [Contributing](https://hermes-agent.nousresearch.com/docs/developer-guide/contributing) | Development setup, PR process, code style |
| [CLI Reference](https://hermes-agent.nousresearch.com/docs/reference/cli-commands) | All commands and flags |
| [Environment Variables](https://hermes-agent.nousresearch.com/docs/reference/environment-variables) | Complete env var reference |

---

## Migrating from OpenClaw

If you're coming from OpenClaw, Hermes can automatically import your settings, memories, skills, and API keys.

**During first-time setup:** The setup wizard (`hermes setup`) automatically detects `~/.openclaw` and offers to migrate before configuration begins.

**Anytime after install:**

```bash
hermes claw migrate              # Interactive migration (full preset)
hermes claw migrate --dry-run    # Preview what would be migrated
hermes claw migrate --preset user-data   # Migrate without secrets
hermes claw migrate --overwrite  # Overwrite existing conflicts
```

What gets imported:
- **SOUL.md** — persona file
- **Memories** — MEMORY.md and USER.md entries
- **Skills** — user-created skills → `~/.hermes/skills/openclaw-imports/`
- **Command allowlist** — approval patterns
- **Messaging settings** — platform configs, allowed users, working directory
- **API keys** — allowlisted secrets (Telegram, OpenRouter, OpenAI, Anthropic, ElevenLabs)
- **TTS assets** — workspace audio files
- **Workspace instructions** — AGENTS.md (with `--workspace-target`)

See `hermes claw migrate --help` for all options, or use the `openclaw-migration` skill for an interactive agent-guided migration with dry-run previews.

---

## Contributing

We welcome contributions! See the [Contributing Guide](https://hermes-agent.nousresearch.com/docs/developer-guide/contributing) for development setup, code style, and PR process.

Quick start for contributors:

```bash
git clone https://github.com/NousResearch/hermes-agent.git
cd hermes-agent
curl -LsSf https://astral.sh/uv/install.sh | sh
uv venv venv --python 3.11
source venv/bin/activate
uv pip install -e ".[all,dev]"
python -m pytest tests/ -q
```

> **RL Training (optional):** To work on the RL/Tinker-Atropos integration:
> ```bash
> git submodule update --init tinker-atropos
> uv pip install -e "./tinker-atropos"
> ```


Install dev dependencies (correct fix)
uv sync --extra dev --extra acp --extra voice
Then:

uv run pytest
uv run pytest tests/acp

uv run pytest tests/cli

uv run pytest tests/tools/transcription_tools.py

uv run pytest tests/tools/tools/tts_tool.py

uv run pytest tests/tools/test_whisper_transcribe.py


tests/agent/test_error_classifier.py

tools/.py

uv run pytest tests/tools/test_whisper_transcribe.py -m integration -n 0 -vv

uv run pytest -m integration -n 0
 ---

## Community

- 💬 [Discord](https://discord.gg/NousResearch)
- 📚 [Skills Hub](https://agentskills.io)
- 🐛 [Issues](https://github.com/NousResearch/hermes-agent/issues)
- 💡 [Discussions](https://github.com/NousResearch/hermes-agent/discussions)

---

## License

MIT — see [LICENSE](LICENSE).

Built by [Nous Research](https://nousresearch.com).

https://github.com/NousResearch/hermes-agent/compare/v2026.4.8...v2026.4.16


Hermes Agent v0.8.0 (2026.4.8)
Python: 3.11.15
OpenAI SDK: 2.32.0
Update available: 2535 commits behind — run 'hermes update'


## Testing

```bash


uv venv venv --python 3.11
source venv/bin/activate
uv pip install -e ".[all,dev]"
python -m pytest tests/ -q

source venv/bin/activate
python -m pytest tests/ -q          # Full suite (~3000 tests, ~3 min)
python -m pytest tests/test_model_tools.py -q   # Toolset resolution
python -m pytest tests/test_cli_init.py -q       # CLI config loading
python -m pytest tests/gateway/ -q               # Gateway tests
python -m pytest tests/tools/ -q                 # Tool-level tests
python -m pytest tests/hermes_cli/test_api_key_providers.py -q                 # Tool-level tests

python -m pytest tests/agent/test_error_classifier.py -q                 # Tool-level tests
python -m pytest tests/tools/test_skills_sync.py -q                 # Tool-level tests
python -m pytest tests/gateway/test_model_switch_persistence.py -q                 # Tool-level tests

python -m pytest tests/run_agent/test_run_agent.py -q                 # Tool-level 

python -m pytest tests/run_agent/test_run_agent_codex_responses.py -q                 # Tool-level 
 
python -m pytest tests/run_agent/test_primary_runtime_restore.py -q                 # Tool-level tests

uv run pytest tests/gateway/test_approve_deny_commands.py

uv run pytest tests/gateway/test_internal_event_bypass_pairing.py


uv run ruff check .

uv run pytest tests/agent/test_skill_commands_reload.py -q
uv run pytest tests/ -q          # Full suite (~3000 tests, ~3 min)

tests/tools/test_send_message_missing_platforms.py


uv run pytest tests/tools/test_approval_mcp.py -q
uv run pytest tests/tools/test_approval.py -q
uv run pytest tests/gateway/test_status_command.py -q



python -m pytest tests/tools/test_managed_server_tool_support.py -q

uv run pytest tests/tools/test_managed_server_tool_support.py -q
uv run pytest tests/gateway/test_internal_event_bypass_pairing.py -q
uv run pytest tests/tools/test_approval.py -q
uv run pytest tests/agent/test_skill_commands_reload.py -q

 

uv run pytest tests/run_agent/test_run_agent_codex_responses.py -q

uv run pytest tests/gateway/test_api_server.py -q

uv run pytest tests/cron/test_scheduler.py -q
uv run pytest tests/tools/test_xai_web_search_tool.py -q


uv run pytest tests/gateway/test_approve_deny_commands.py -q
uv run pytest tests/agent/test_model_metadata.py -q

uv run pytest tests/cron/test_scheduler.py -q
uv run pytest tests/test_atomic_replace_symlinks.py -q

uv run pytest tests/tools/test_cronjob_tools.py -q
uv run pytest tests/cron/test_cron_no_agent.py -q
 
uv run pytest tests/cron/test_python_cron_no_agent.py -q


uv run pytest tests/tools/test_skills_sync.py -q                 # Tool-level 

uv run pytest tests/run_agent/test_run_agent.py -q      

uv run pytest tests/plugins/memory/test_numpy_warning.py -q     

uv run pytest tests/plugins/memory/test_holographic_import.py -q      

 

uv run pytest tests/plugins/memory/test_holographic_memory_write.py -q      
 
uv run pytest tests/plugins/memory/test_holographic_profiles.py -q

uv run pytest tests/plugins/memory/test_holographic_lifecycle_stage3.py -q

uv run pytest tests/plugins/memory/test_holographic_fixes.py -q

# Memory-provider lifecycle (session boundaries vs. switches vs. resource release)
uv run pytest tests/run_agent/test_memory_provider_shutdown.py -q
uv run pytest tests/run_agent/test_memory_provider_release.py -q
uv run pytest tests/gateway/test_session_boundary_hooks.py -q
uv run pytest tests/gateway/test_resume_command.py -q
uv run pytest tests/gateway/test_branch_command.py -q
uv run pytest tests/gateway/test_config_signature_release.py -q
uv run pytest tests/gateway/test_fallback_eviction_release.py -q
uv run pytest tests/gateway/test_session_expiry_watcher.py -q
uv run pytest tests/plugins/memory/test_holographic_profiles.py -q
uv run pytest tests/agent/test_auxiliary_client.py -q
uv run pytest tests/gateway/test_telegram_clarify_buttons.py -q
uv run pytest tests/gateway/test_telegram_approval_buttons.py -q
uv run pytest tests/tools/test_local_env_blocklist.py -q
uv run pytest tests/hermes_cli/test_api_key_providers.py -q

uv run pytest tests/run_agent/test_compatibility_surface.py -q

uv run pytest test_retry_utils.py -q

uv run pytest tests/plugins/memory -q


generate summary on this commit :

git diff > diff.txt

tests/.py

tests/

uv version --bump patch
git log --oneline --decorate --graph > log.txt
tests/

uv sync --all-extras --dev

uv run pytest --showconfig

test

```

https://github.com/NousResearch/hermes-agent/releases/tag/v2026.4.13


to do  : https://github.com/NousResearch/hermes-agent/pull/26534/changes#diff-4115cf9cf090264f6aa081cbf99d8d067cc5ce99b85dd58da3c1ed3af0ac6a66

https://github.com/NousResearch/hermes-agent/pull/108294


Item	Purpose	For your fork
#18746	Detect dangerous HERMES_HOME fallback	Backport concept
#18600	Proposed strict failure instead of fallback	Study, don't copy
#19810	Propagate HERMES_HOME into cron subprocesses	Backport concept
#18594	Root-cause report for cross-profile corruption	Required reading
#5947	Multiple profile-isolation leaks	Required audit list
#8669	HOME override breaking path resolution	Required design input
#10376	Clone/cross-profile isolation problems	Useful hardening
#38008	Agent isn't told it is profile-scoped	Later improvement



#!/bin/bash
set -euo pipefail

BACKUP="/backup/hermes/$(date +%Y%m%d-%H%M%S)"

mkdir -p "$BACKUP"

cp ~/.hermes/memories/MEMORY.md "$BACKUP/" || true
cp ~/.hermes/memories/USER.md "$BACKUP/" || true

sqlite3 ~/.hermes/memory_store.db \
  ".backup '$BACKUP/memory_store.db'"

tar -czf "$BACKUP.tar.gz" -C "$BACKUP" .
