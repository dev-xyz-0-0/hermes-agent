# R1 — Rollback Runbook

**Branch:** `main` @ `558b68d0583`
**Purpose:** Procedures for rolling back Holographic Memory P0–P2.5 features.
**Status:** Pre-deployment documentation only. No rollback actions taken.

## Rollback Philosophy

All P0–P2.5 features are behind opt-in feature gates (default `false`). Rolling back a feature requires only setting its config key to `false`. No schema migrations were introduced, so no database schema rollback is needed.

## Immediate Rollback Triggers

| Trigger | Action | Result |
|---------|--------|--------|
| Cross-namespace data leakage | Set `profile_isolation=true` (already default) | Namespaces re-isolated |
| Fact store corruption | Restore from backup (`fact_store backup`/`restore_from_backup`) | Pre-corruption state recovered |
| Migration failure | Set `migration_enabled=false` | Migration writes stop immediately |
| Unexpected trust changes | Set `scoring.separated_ranking_enabled=false` | Legacy ranking restored |
| Export writing to unmanaged files | Set `memory_export_enabled=false` | Export path disabled |
| Memory review quality issues | Keep `memory_review_enabled=false` (NO-GO) | LLM review path inactive |

## Feature-Level Rollback Procedures

### 1. Disable Any Feature

```yaml
# In ~/.hermes/config.yaml
plugins:
  hermes-memory-store:
    <feature_key>: false
```

No restart required — the provider reads config on `initialize()`. Re-initialize the provider or restart the session to pick up changes.

### 2. Disable All P0–P2.5 Features (Full Rollback)

```yaml
plugins:
  hermes-memory-store:
    auto_capture: false
    memory_review_enabled: false
    memory_lint_enabled: false
    memory_export_enabled: false
    memory_topic_indexing_enabled: false
    memory_hierarchical_retrieval_enabled: false
    memory_compiled_snapshots_enabled: false
    unified_ingestion: false
    migration_enabled: false
    maintenance_scheduling_enabled: false
    shared_memory_enabled: false
    backup_enabled: false
    retrieval_telemetry: false
    use_trigram: false
    scoring.separated_ranking_enabled: false
```

Core features (auto_recall, consolidation_enabled, profile_isolation, diagnostics_enabled) remain ON as they are existing production behavior.

### 3. Restore Database from Backup

If the holographic database is corrupted:

```bash
# List backups
hermes memory backup --list

# Restore from a specific backup
hermes memory restore --from <backup_path>

# Or via fact_store action
fact_store(action="restore_from_backup", backup_path="<path>")
```

### 4. Remove Export Vault

If Markdown/Obsidian export was enabled and produced unwanted files:

1. Set `memory_export_enabled=false`
2. Manually delete the export vault directory (files outside SQLite are not managed by Hermes)
3. No database cleanup needed — export is read-only w.r.t. SQLite

## Database Safety

- No schema migrations were introduced in P0–P2.5
- All tables are additive (topic_index, compiled_snapshots, etc.)
- Existing fact/relationship/entity tables are unchanged
- No data loss from disabling any feature

## Verification After Rollback

1. Confirm provider initializes without errors
2. Verify facts are still readable (no data loss)
3. Confirm disabled features produce no-op responses
4. Run holographic test suite to confirm no regressions:
   ```bash
   .venv/bin/python -m pytest tests/plugins/memory/ -q
   ```
