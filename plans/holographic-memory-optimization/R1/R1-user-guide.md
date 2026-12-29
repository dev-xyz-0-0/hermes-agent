# R1 — User Guide: Holographic Memory

**Branch:** `main` @ `558b68d0583`
**Purpose:** Operator and user guide for Holographic Memory P0–P2.5 features.

## Overview

Holographic Memory is a local SQLite fact store with FTS5 search, trust scoring, HRR-based compositional retrieval, and optional advanced features (topic indexing, hierarchical retrieval, Markdown export, etc.).

All advanced features are disabled by default. Enable them individually in `~/.hermes/config.yaml` under `plugins.hermes-memory-store`.

## Configuration

Edit `~/.hermes/config.yaml`:

```yaml
plugins:
  hermes-memory-store:
    # Enable automatic memory recall (ON by default)
    auto_recall: true

    # Enable Markdown/Obsidian knowledge export
    memory_export_enabled: false

    # Enable hierarchical L0/L1/L2 retrieval
    memory_hierarchical_retrieval_enabled: false

    # Enable topic indexing / Maps of Content
    memory_topic_indexing_enabled: false

    # Enable memory linting/pruning (read-only findings)
    memory_lint_enabled: false

    # Enable injected-memory compaction/migration
    migration_enabled: false

    # Enable backup
    backup_enabled: false

    # LLM-assisted memory review — DISABLED (NO-GO decision)
    memory_review_enabled: false
```

## Feature Gates Reference

| Config Key | Default | Description |
|------------|---------|-------------|
| `auto_recall` | true | Automatically inject relevant stored facts before each turn |
| `consolidation_enabled` | true | Deduplicate/supersede/forget via consolidation |
| `profile_isolation` | true | Isolate facts by chat/profile identity |
| `diagnostics_enabled` | true | Track operational counters |
| `memory_export_enabled` | false | Markdown/Obsidian knowledge export (one-way, read-only to SQLite) |
| `memory_hierarchical_retrieval_enabled` | false | Progressive topic-abstract → overview → full-fact context |
| `memory_topic_indexing_enabled` | false | Topic indexing / Maps of Content |
| `memory_compiled_snapshots_enabled` | false | Persistent compiled topic snapshots |
| `memory_review_enabled` | false | LLM-assisted memory review (disabled — NO-GO) |
| `memory_lint_enabled` | false | Memory linting and controlled pruning |
| `migration_enabled` | false | Injected-memory compaction/migration |
| `backup_enabled` | false | Opportunistic auto-backup |
| `shared_memory_enabled` | false | Read-only cross-namespace shared memory |
| `use_trigram` | false | Trigram FTS5 for partial-identifier lookup |
| `retrieval_telemetry` | false | Content-free retrieval telemetry |
| `scoring.separated_ranking_enabled` | false | Separated trust/usefulness/freshness scoring |

## Memory Export (P2.5)

When `memory_export_enabled=true`, the following `fact_store` actions are available:

- `export_plan` — Read-only: lists what would be exported to the vault
- `export_status` — Read-only: shows current export manifest state
- `export_apply` — Writes Markdown files to the vault (requires `confirm=true`)

Export properties:
- **Namespace-scoped**: only exports facts for the current namespace
- **Read-only to SQLite**: never modifies the database
- **Atomic writes**: temp file + fsync + rename
- **Dry-run**: `export_plan` performs zero writes
- **Sensitive filtering**: fail-closed — sensitive content is omitted, never leaked
- **Forgotten facts excluded**: tombstoned/superseded facts never appear in exports

## Trust & Safety

- Default trust for new facts: 0.5 (configurable via `default_trust`)
- Minimum trust for recall: 0.3 (configurable via `min_trust_threshold`)
- **No autonomous trust adjustments** — trust scores only change via explicit user feedback
- **No automatic deletion** — facts are only removed via explicit `remove_fact` or consolidation
- **No LLM-assisted memory review** — `memory_review_enabled` is false (NO-GO decision)

## Profile Isolation

When `profile_isolation=true` (default), facts are scoped by chat/profile identity. One gateway chat cannot read or write another chat's memory. CLI usage uses a shared default namespace.

## Backup & Restore

When `backup_enabled=true`, the provider takes opportunistic native backups. Manual backups are always available:

```
hermes memory backup
hermes memory restore --from <backup_path>
```

## Known Limitations

- LLM-assisted memory review is disabled (NO-GO) — no autonomous fact review or trust adjustment
- No cross-namespace writes — shared memory is read-only only
- Export is one-way (SQLite → Markdown); no Markdown-to-SQLite synchronization
- No schema migrations — all tables are additive

## Support

For issues, check diagnostics output:
```
fact_store(action="diagnostics")
```
