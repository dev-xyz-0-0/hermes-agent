# R1 — Deployment Runbook

**Branch:** `main` @ `558b68d0583`
**Purpose:** Procedures for deploying Holographic Memory P0–P2.5 features when authorized.
**Status:** Pre-deployment documentation only. No deployment actions taken.

## Pre-Deployment Checklist

- [ ] All P0–P2.5 phases validated (see R1-validation-results.json)
- [ ] Full regression suite passes: 13,784 tests, 0 failures
- [ ] NumPy and non-NumPy environments verified
- [ ] Ruff lint passes on source code
- [ ] git diff --check clean
- [ ] P1.5G NO-GO preserved: `memory_review_enabled=false`
- [ ] No new dependencies introduced
- [ ] No schema migrations required

## Feature Gate Defaults

All P0–P2.5 features are disabled by default unless explicitly noted as ON:

| Config Key | Default | Effect |
|------------|---------|--------|
| `auto_recall` | true | Automatic memory recall before each turn |
| `consolidation_enabled` | true | Deduplicate/supersede/forget via consolidation |
| `fuzzy_dedup_enabled` | true | N-gram duplicate detection in consolidation |
| `profile_isolation` | true | Namespace isolation by chat/profile identity |
| `diagnostics_enabled` | true | Operational counters for diagnostics action |
| `memory_export_enabled` | false | Markdown/Obsidian knowledge export |
| `memory_hierarchical_retrieval_enabled` | false | L0/L1/L2 hierarchical retrieval |
| `memory_topic_indexing_enabled` | false | Topic indexing / Maps of Content |
| `memory_compiled_snapshots_enabled` | false | Persistent compiled topic snapshots |
| `memory_review_enabled` | false | LLM-assisted memory review (NO-GO) |
| `memory_lint_enabled` | false | Memory linting/pruning |
| `migration_enabled` | false | Injected-memory compaction/migration |
| `backup_enabled` | false | Opportunistic auto-backup |
| `shared_memory_enabled` | false | Cross-namespace shared memory |
| `use_trigram` | false | Trigram FTS5 candidate generation |
| `retrieval_telemetry` | false | Content-free retrieval telemetry |
| `scoring.separated_ranking_enabled` | false | Separated trust/usefulness/freshness scoring |
| `unified_ingestion` | false | Unified ingestion contract |
| `maintenance_scheduling_enabled` | false | Scheduled maintenance hooks |
| `auto_capture` | false | Automatic fact extraction from conversation |

## Deployment Steps

1. **Update config** — Add `plugins.hermes-memory-store` section to `~/.hermes/config.yaml` using `R1-feature-configuration.yaml` as a template. Only override keys that need non-default values.

2. **Verify imports** — Confirm `plugins.memory.holographic` imports cleanly in the target Python environment:
   ```bash
   .venv/bin/python -c "from plugins.memory.holographic import HolographicMemoryProvider; print('OK')"
   ```

3. **Enable features selectively** — Set desired feature gates to `true` in config.yaml. Features are additive; enabling one does not affect others.

4. **Smoke test** — Initialize the provider with a temp database and verify basic write/recall/export operations work.

5. **Monitor** — Watch diagnostics output for error counts, recall latency, and token budget compliance.

## Post-Deployment Verification

- Confirm no cross-namespace leakage (profile isolation active)
- Verify auto-recall respects `recall_max_tokens` budget
- Confirm export operations are read-only w.r.t. SQLite
- Verify forgotten facts do not appear in derived snapshots or exports

## Rollback Triggers

See `R1-rollback-runbook.md` for rollback procedures. Immediate rollback triggers:
- Any cross-namespace data leakage
- Fact store corruption or migration failure
- Unexpected trust score changes
- Export writing to unmanaged user files
