# Stage 2 Report — Holographic Memory Technical Baseline

**Status:** Audit only. No production code, tests, configuration, databases, or runtime services were modified.
**Prepared for:** Stage 3 — algorithm-by-algorithm comparison with Context Mode.
**Reference document:** `plans/context-mode-holographic-update/context_mode_algorithm_technical_guide.md`
**Primary audit scope:** `plugins/memory/holographic/` (all 16 Python modules + `plugin.yaml`)
**Secondary scope (read-only):** Integration points in `run_agent.py`, `agent/memory_manager.py`, `agent/tool_executor.py`, `agent/memory_provider.py`, `hermes_cli/memory_setup.py`

---

## 1. Executive Summary

The Holographic Memory plugin is a local, SQLite-backed structured fact store with entity resolution, trust scoring, and optional Holographic Reduced Representation (HRR) vector retrieval. It is one of several memory providers (alongside Builtin, Hindsight, ByteRover, Mem0, Honcho) registered through Hermes' `MemoryManager`.

**Core identity:**
- Plugin name: `holographic` (`plugins/memory/holographic/plugin.yaml`, L1-4)
- Provider class: `HolographicMemoryProvider` (`plugins/memory/holographic/__init__.py`, L553)
- Registration entry point: `register(ctx)` (`__init__.py`, L2150-2152)
- Config section: `plugins.hermes-memory-store` in `config.yaml`
- Exposed tools: `fact_store`, `fact_feedback` (`__init__.py`, L1450-1451)

**Key architectural traits:**
- **Namespace isolation (PR 3):** Multi-tenant gateway platforms (Telegram, Discord, Slack, WhatsApp, Home Assistant, Signal) get chat-scoped namespaces (`platform:chat_id[:thread_id]`); missing chat identity fails closed. CLI/single-tenant platforms use an empty namespace. (`scope.py`, `__init__.py:_resolve_namespace` L1020-1045)
- **Hybrid retrieval:** FTS5 candidate generation → Jaccard token-overlap rerank → optional HRR cosine similarity → trust weighting → optional temporal decay (`retrieval.py:FactRetriever.search`, L73-210)
- **Atomic facts:** Max 8,192 chars / 32,768 UTF-8 bytes per fact, never split (`storage_policy.py`, L10-11)
- **Consolidation:** Exact match → token-overlap → optional fuzzy n-gram duplicate evidence → supersede/forget/noop (`consolidation.py`, L257-402)
- **Automatic capture:** Deterministic rule-based extraction on `sync_turn()`, with optional LLM hybrid fallback on a bounded worker (`capture.py`, `__init__.py:sync_turn` L1234-1282)
- **Automatic recall:** `prefetch()` injects top-k facts into the user message each turn (`__init__.py`, L1095-1164)
- **HRR:** Phase-vector VSA (bind = phase addition, unbind = phase subtraction, bundle = circular mean), requires NumPy (`holographic.py`, L43-203)
- **Observability:** Diagnostics, telemetry (read-only, content-free), benchmark, maintenance, backup, viewer

---

## 2. Module-by-Module Audit

### 2.1 `__init__.py` — Provider registration, config, lifecycle, tool dispatch

**File:** `plugins/memory/holographic/__init__.py` (2147 lines)

**Class `HolographicMemoryProvider`** (L553-2147) extends `MemoryProvider` (`agent/memory_provider.py`).

**`__init__`** (L556-669): Loads config via `_load_plugin_config()` (L223-231), which reads `plugins.hermes-memory-store` from the raw YAML config. Sets defaults:
- `min_trust_threshold` → 0.3 (L560)
- `auto_recall` → True (L563); `recall_top_k` clamped 1-20 (L564); `recall_max_tokens` clamped 50-4000 (L565); `recall_timeout_ms` clamped 10-5000 (L566)
- `auto_capture` → False (opt-in, L572); `consolidation_enabled` → True (L573); `fuzzy_dedup_enabled` → True (L580)
- `max_facts_per_turn` clamped 1-10 (L591); `capture_timeout_ms` clamped 10-5000 (L592)
- `extraction_mode` → "rules" (L594); `hybrid_capture_timeout_ms` (L595)
- `profile_isolation` → True (L609); `_namespace = ""`; `_isolation_blocked = False` (L610-611)
- `_retrieval_scope` (P0.4B trusted scope, L617)
- `shared_memory_enabled` → False (L628); `shared_memory_categories` (L632)
- `backup_enabled` → False (L633); `backup_retention` → 14 days (L634); `backup_interval_hours` → 24 (L639)
- `retrieval_telemetry` → False (L650); `retrieval_telemetry_retention` → 1000 (L651)
- `_hrr_available = hrr._HAS_NUMPY` (L663)

**`name`** (L672-673): returns `"holographic"`.

**`is_available`** (L675-676): returns `self._store is not None`.

**`save_config`** (L678-703): Persists config to `config.yaml` under `plugins.hermes-memory-store`.

**`get_config_schema`** (L705-876): Returns the full JSON schema for all plugin config keys with types, defaults, descriptions, and validation ranges.

**`initialize(session_id, **kwargs)`** (L878-968):
- Creates `MemoryStore` at `db_path` (default `memory_store.db` under `HERMES_HOME`) (L897-906)
- Creates `FactRetriever` with temporal decay, HRR weight, telemetry (L907-914)
- Resolves identity: `chat_id`, `thread_id`, `user_id`, `user_name` from kwargs (L917-922)
- Resolves `RetrievalScope` via `resolve_scope()` — **fail closed** on RuntimeError (missing chat ID for multi-tenant platform) → `_isolation_blocked = True` (L933-956)
- Sets `_write_enabled = False` for agent_context in `("cron", "flush", "subagent")` (L928)
- Starts hybrid capture thread pool if `extraction_mode == "hybrid"` (L964-965)
- Runs opportunistic auto-backup (L968)

**`_resolve_namespace`** (L1020-1045): Returns `(namespace, blocked)`.
- `profile_isolation` disabled → `("", False)`
- Not a multi-tenant platform → `("", False)` (CLI unaffected)
- Multi-tenant + `chat_id` → `(f"{platform}:{chat_id}", False)`
- Multi-tenant without `chat_id` → `("", True)` **fail closed**

**`system_prompt_block`** (L1051-1093): Returns a static markdown block for the system prompt. Fail-closed if no trusted scope. Reports fact count, HRR availability, recall status.

**`prefetch(query, session_id)`** (L1095-1164): Automatic recall. Returns `""` if isolation blocked, auto_recall disabled, no retriever, or empty query. Pipeline:
1. `_informative_terms(query)` — needs ≥2 terms or not in `_LOW_INFO` (L1100-1102)
2. `retriever.search()` with namespace + scope (L1111-1114)
3. `_scan_candidates()` — coverage filter, recency filter, recallability filter, deadline-aware (L1117-1119)
4. Optional shared-memory search (allowlisted categories) (L1123-1139)
5. `_apply_token_budget()` — formats facts as lines, trims to recall_max_tokens (L1141)
6. `_remember()` — tracks injected facts per session/turn to avoid repeats (L1142-1143)
7. Returns fenced markdown block or `""` (L1158-1160)

**`_scan_candidates`** (L1166-1181): Filters candidates by coverage (`_coverage` ≥ min_coverage), recency (`_not_recent`, repeat_turns gate), recallability (`_recallable`, withholds problematic facts). Returns True if deadline hit.

**`_apply_token_budget`** (L1183-1208): Greedy token-budget admission. Always keeps at least the first fact (truncated). Uses `_approx_tokens` and `_one_line` (max 300 chars).

**`sync_turn(user_content, assistant_content, session_id)`** (L1234-1282): PR 2 automatic capture. Called once per completed turn (synchronous, on critical path). Idempotency guard via `turn_hash = sha1(session_id || user_content)`. Extracts candidates via `capture.extract_candidates()`, then `_apply_candidates()`. If zero candidates and hybrid mode eligible, queues hybrid capture (`_queue_hybrid_capture`).

**`_apply_candidates`** (L1193-1270 region — actually part of sync_turn flow): Applies consolidation plan for each candidate.

**`_queue_hybrid_capture`** (L1284-1295): Submits `_run_hybrid_capture` to a single-worker `ThreadPoolExecutor`. Uses `observe_future` from `hermes_exception_hooks`.

**`_run_hybrid_capture`** (L1297-1344): Calls `agent.auxiliary_client.call_llm(task="memory_capture", ...)` with a structured JSON prompt. Parses via `capture.candidates_from_json()`. Handles RuntimeError, TimeoutError, generic exceptions. Then `_apply_candidates()`.

**`get_tool_schemas`** (L1450-1451): Returns `[FACT_STORE_SCHEMA, FACT_FEEDBACK_SCHEMA]`.

**`_refresh_scope`** (L1453-1483): Re-resolves RetrievalScope on each tool call (picks up identity changes for long-lived gateway connectors). Fail closed on RuntimeError.

**`handle_tool_call(tool_name, args, **kwargs)`** (L1485-1499): Refreshes scope, checks `_isolation_blocked` (returns the exact fail-closed error string documented in TODO.md), dispatches to `_handle_fact_store` or `_handle_fact_feedback`.

**`on_memory_write(action, target, content, metadata)`** (L1510-1587): Mirrors BuiltinMemoryProvider writes (`add`/`replace`/`remove`) into Holographic as mirrored facts. Uses `validate_atomic_fact`, `_canonicalize_memory_fact`, `_find_fact_id_by_content`. Runs inside `store.transaction()` + `defer_bank_rebuilds()`.

**`_handle_fact_store(args)`** (L1757-1882): Main tool dispatch. Actions:
- `add`: validate, `store.add_fact()` inside transaction+defer_bank_rebuilds, record source "tool" (L1768-1780)
- `get`: `_handle_get_action` (L1782-1783)
- `search`: `retriever.search()` with namespace+scope, returns JSON (L1785-1794)
- `probe`/`related`/`reason`/`contradict`: HRR-based retrieval (L1796-1813)
- `update`: `store.update_fact()` with trust_delta, tags, category (L1815-1834)
- `remove`: `store.remove_fact(tombstone=True)` (L1836-1848)
- `list`: `store.list_facts()` (L1850-1858)
- `stats`: `store.stats()` (L1860-1861)
- `history`: `store.get_history()` (L1863-1865)
- `diagnostics`: `self._diagnostics()` (L1867-1868)
- `backup`: `self._handle_backup_action()` (L1870-1871)
- `share`: `self._handle_share_action()` (L1873-1874)

**`_handle_fact_feedback`** (L2082-2119): Records helpful/unhelpful feedback on a fact, updates trust score.

**`_auto_extract_facts`** (L2121-2147): Extracts facts from conversation history.

**`backup` / `restore_from_backup`** (L2042-2080): Delegates to `backup.py`.

**`register(ctx)`** (L2150-2152): `ctx.register_memory_provider(HolographicMemoryProvider(config=_load_plugin_config()))`.

**Supporting helpers** (L1-670): `_load_plugin_config`, `_limit`, `_sanitized_timestamp`, `_one_line`, `_approx_tokens`, `_hidden_char`, `_looks_like_secret_value`, `_has_credential`, `redact_secret_shapes`, `_fact_problem`, `_third_person`, `_canonicalize_memory_fact`, `preview_capture`, `_recall_problem`, `_informative_terms`, `_coverage`, `_revision`.

**Write firewall** (documented in README L1597-1607): `_fact_problem()` rejects content with credentials, prompt injection patterns, hidden characters, oversized content.

**Recall firewall** (README L1607-1617): `_recall_problem()` withholds facts containing credentials/prompt injection from recall output.

---

### 2.2 `store.py` — SQLite schema, persistence, transactions, indexing

**File:** `plugins/memory/holographic/store.py` (2638 lines)

**Class `MemoryStore`** (L362-2638): SQLite-backed fact store with entity resolution and trust scoring.

**`__init__`** (L365-404):
- `db_path` defaults to `HERMES_HOME / "memory_store.db"` (uses `get_hermes_home()`, profile-safe)
- `default_trust` clamped via `_clamp_trust` (L313-314)
- `hrr_dim` (default 1024)
- `sqlite3.connect(check_same_thread=False, timeout=10.0)` (L379-383)
- `threading.RLock()` (L384)
- `_txn_depth` (Phase 4 batch transactions) (L390)
- `_defer_bank_rebuild_depth` / `_pending_bank_rebuilds` (Phase 4) (L401-402)
- Calls `_init_db()` (L404)

**Transaction primitives** (L406-469):
- `transaction()` — reentrant/nestable context manager, `BEGIN IMMEDIATE`, commit/rollback on outermost exit, rollback-only propagation on nested failure
- `_maybe_commit()` (L471-474): no-op while inside a transaction
- `defer_bank_rebuilds()` (L477-510): records (namespace, category) pairs instead of rebuilding immediately
- `_savepoint()` (L513-531)

**`_init_db`** (L537-591):
- `PRAGMA busy_timeout=5000`, `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL` (L539-544)
- `executescript(_SCHEMA)` creates all tables (L554)
- Idempotent `ALTER TABLE ... ADD COLUMN` migrations for `hrr_vector`, `status`, `superseded_by`, `source_type`, `extraction_method`, `confidence`, `namespace` (L560-579)
- Creates `idx_facts_namespace` and `idx_facts_content_namespace` (unique on content+namespace) (L586-587)
- `_migrate_drop_global_content_unique()` (L589): drops pre-PR3 global UNIQUE(content) constraint via table rebuild
- `_migrate_entity_relationships()` (L681-817): creates `entity_relationships` and `relationship_evidence` tables
- `_finalize_schema_version()` (L652-668)

**Schema tables** (from `_SCHEMA` and TECHNICAL.md L201-402):
- `facts`: fact_id (PK AUTOINCREMENT), content, category, tags, trust_score, retrieval_count, helpful_count, created_at, updated_at, status, superseded_by, source_type, extraction_method, confidence, namespace, hrr_vector (BLOB)
- `facts_fts`: FTS5 virtual table on content (external content table linked to facts)
- `entities`: entity_id, name, alias, namespace
- `fact_entities`: fact_id, entity_id
- `fact_sources`: fact_id, via, platform, chat_id, thread_id, session_id, author
- `forgotten_facts`: fact_id, reason, created_at
- `memory_banks`: namespace, category, vector_blob, rebuilt_at
- `schema_metadata`: key, value
- `entity_relationships`: relationship_id, source_entity_id, target_entity_id, relationship_type, namespace, strength, confidence, extraction_method, source_fact_id, target_fact_id, status, created_at
- `relationship_evidence`: evidence_id, relationship_id, fact_id, weight, created_at
- `retrieval_events`: event_id, namespace_digest, fact_id, fts_score, jaccard_score, hrr_score, temporal_multiplier, trust_multiplier, final_rank, algorithm_version, created_at

**`add_fact`** (L1094-1153): Validates via `validate_atomic_fact()`, INSERT, deduplicates by (content, namespace) UNIQUE constraint. On duplicate against active fact → returns existing fact_id. On duplicate against superseded history → raises `FactUnavailableError`. Extracts entities (`_extract_entities`, `_resolve_entity`, `_link_fact_entity`). Computes HRR vector (`_compute_hrr_vector`). Rebuilds bank (`rebuild_bank`).

**`search_facts`** (L1155-1217): FTS5 full-text search. Requires namespace or scope (`_resolve_store_namespace` — None is never unrestricted). SQL joins `facts` with `facts_fts` on rowid, filters by trust_score, category, namespace, status. Orders by `fts.rank, trust_score DESC`. Increments `retrieval_count` for returned facts.

**`update_fact`** (L1324-1405): Updates content/trust/tags/category. Supersedes old version, inserts new version.

**`supersede_fact`** (L1408-1509): Marks old fact as superseded, creates replacement.

**`remove_fact`** (L1608-1662): Soft-delete with tombstone (default `tombstone=True`). Records in `forgotten_facts`.

**`list_facts`** (L1694-1736): Lists facts with optional category/min_trust/limit/namespace/scope filters.

**`stats`** (L1273-1321): Returns fact counts by status, trust distribution, etc.

**`record_source`** (L1251-1271): Records provenance in `fact_sources`.

**`record_feedback`** (L1738-1803): Updates helpful_count and trust_score.

**HRR/bank methods:**
- `_compute_hrr_vector` (L1885-1907): Computes HRR vector for a fact, stores as BLOB
- `rebuild_bank` (L1909-1959): Rebuilds the memory_bank vector for a (namespace, category) pair
- `rebuild_all_vectors` (L1965-2013): Recomputes HRR vectors for all fact rows (including superseded)

**Relationship methods** (L2053-2513): `upsert_relationship`, `remove_relationship`, `list_relationships_for_entity`, `relationship_neighbors`, `invalidate_relationships_for_fact`, `mark_relationships_stale_for_fact`, `evidence_active_for_relationship`, `get_relationship_evidence_summary`.

**Telemetry methods** (L2520-2620): `insert_retrieval_event`, `prune_retrieval_events`, `set_retrieval_feedback`, `find_latest_pending_retrieval_event`.

**`_resolve_store_namespace`** (L23-50): Resolves namespace from explicit namespace param, scope, or operation name. Raises if scope is MaintenanceScope used for ordinary read.

---

### 2.3 `retrieval.py` — Retrieval algorithms, ranking, filtering

**File:** `plugins/memory/holographic/retrieval.py` (848 lines)

**Class `FactRetriever`** (L39-848): Multi-strategy fact retrieval with trust-weighted scoring.

**`__init__`** (L42-71): Configurable weights `fts_weight=0.4`, `jaccard_weight=0.3`, `hrr_weight=0.3`, `temporal_decay_half_life=0` (disabled), `hrr_dim=1024`. Auto-redistributes weights if NumPy unavailable (fts=0.6, jaccard=0.4, hrr=0.0).

**`search(query, category, min_trust, limit, namespace, scope)`** (L73-210): Hybrid search pipeline:
1. Resolve namespace + shared categories from scope or legacy namespace (L98-100)
2. **Stage 1:** FTS5 candidates — `limit * 3` from primary namespace (L105-107); shared namespace candidates filtered by shared_categories allowlist (L112-120)
3. **Stage 2:** Rerank — Jaccard token overlap + FTS5 rank + HRR similarity, combined as weighted sum: `relevance = fts_weight*fts + jaccard_weight*jaccard + hrr_weight*hrr_sim`; then `score = relevance * trust_score`; optional temporal decay `score *= 0.5^(age_days/half_life)` (L133-162)
4. Sort by score desc, return top `limit` (L175-176)
5. Increment `retrieval_count` for returned facts (L184-198)
6. Strip raw HRR bytes from results (L201-202)
7. Phase 8 telemetry: `record_retrieval_event()` (failure-swallowed) (L207-208)

**`_resolve_scope_params`** (L212-246): Resolves namespace and shared_categories from scope or legacy namespace. Rejects `namespace=None` without scope (never unrestricted).

**`_fts_candidates`** (L688-768): FTS5 candidate generation with OR fallback when AND-of-all-tokens misses. Sanitizes query via `_sanitize_fts_query`.

**`_sanitize_fts_query`** (L771-797): Escapes FTS5 special characters.

**`_tokenize`** (L800-813): Lowercase, split on whitespace, strip punctuation.

**`_jaccard_similarity`** (L816-822): Token overlap Jaccard.

**`_temporal_decay`** (L824-848): `0.5^(age_days / half_life)`.

**`probe(entity, ...)`** (L268-364): HRR-based — finds facts mentioning an entity by unbinding entity+role_entity from fact vectors.

**`related(entity, ...)`** (L366-441): Finds facts related to an entity via shared entities.

**`reason(entities, ...)`** (L443-528): Multi-entity reasoning — finds facts containing all specified entities.

**`contradict(...)`** (L530-644): Finds potentially contradicted facts (superseded pairs with similar content).

**`_score_facts_by_vector`** (L646-686): Pure HRR similarity scoring against a target vector.

---

### 2.4 `holographic.py` — HRR encoding and similarity

**File:** `plugins/memory/holographic/holographic.py` (203 lines)

Holographic Reduced Representations using **phase vectors** (angles in [0, 2π)). Requires NumPy (graceful degradation — only keyword search works without it).

**Operations:**
- `encode_atom(word, dim=1024)` (L43-67): Deterministic phase vector from SHA-256 counter blocks. Cross-platform reproducible.
- `bind(a, b)` (L70-77): Circular convolution = element-wise phase addition `(a + b) % 2π`
- `unbind(memory, key)` (L80-87): Circular correlation = phase subtraction `(memory - key) % 2π`
- `bundle(*vectors)` (L90-98): Superposition via circular mean of complex exponentials
- `similarity(a, b)` (L101-108): Phase cosine similarity `mean(cos(a - b))`, range [-1, 1]
- `encode_text(text, dim=1024)` (L111-132): Bag-of-words bundle of token atom vectors
- `encode_fact(content, entities, dim=1024)` (L135-160): Structured encoding — content bound to ROLE_CONTENT, each entity bound to ROLE_ENTITY, all bundled. Enables algebraic extraction: `unbind(fact, bind(entity, ROLE_ENTITY)) ≈ content_vector`
- `phases_to_bytes` / `bytes_to_phases` (L163-176): Serialization (8 KB at dim=1024)
- `snr_estimate(dim, n_items)` (L179-203): SNR = sqrt(dim / n_items); warns when SNR < 2.0 (n_items > dim/4)

---

### 2.5 `capture.py` — Automatic memory capture

**File:** `plugins/memory/holographic/capture.py` (498 lines)

**Class `FactCandidate`** (L155-160): content, operation (statement/correction/forget), scope, old_text, confidence.

**`rejection_reason(text, for_hybrid)`** (L183-206): Returns stable reason for unsafe/low-signal text: too_short, atomic policy violation, question, hypothetical, tentative, reported_or_quoted, prompt_injection, explanatory_request.

**`eligible_for_hybrid(text)`** (L209-227): Stricter than deterministic extractor — questions and unsafe forms never reach the model. Explicit memory control (forget/correction) eligible. Declarative first-person/project language eligible.

**`normalize_scope(scope, content)`** (L230-244): Canonicalizes semantic scope (""→"user", "project:name" preserved). Never accepts authorization namespace.

**`extract_candidates(text, max_candidates=5)`** (L329-498): Deterministic sentence-level extraction. Splits on sentence boundaries, applies `_looks_rejectable()` (question, hypothetical, tentative, fully quoted, reported speech, prompt injection), computes scope hint via `_scope_hint()`.

**`candidates_from_json(payload, max_candidates, source_text)`** (L256-302): Validates untrusted LLM JSON output. Strips markdown fences, forbids model-supplied namespace/source/category/trust fields, validates atomic fact bounds, confidence in [0,1].

---

### 2.6 `consolidation.py` — Deduplication and consolidation

**File:** `plugins/memory/holographic/consolidation.py` (402 lines)

**Class `ConsolidationResult`** (L92-100): action (inserted/ignored/superseded/forgotten/noop), fact_id, related_id, reason, strategy, fuzzy_score.

**`plan_candidate(candidate, existing_facts, fuzzy_enabled, fuzzy_ngram_threshold)`** (L257-339): Decides the consolidation action:
- Exact match → ignored (duplicate)
- High token overlap → superseded (correction)
- Fuzzy n-gram match (Phase 3) → superseded with fuzzy_ngram strategy
- Value swap guard (`_is_value_swap`) prevents treating different values as duplicates
- Forget target matching → forgotten
- Otherwise → inserted

**`classify_and_apply`** (L357-402): Executes the plan via `add_fact` / `supersede_fact` / `remove_fact`.

**`_search_existing`** (L342-354): Finds existing facts in the same namespace for comparison.

**`_rank_matches`** (L180-191): Ranks by token overlap, detects ties.

**`_fuzzy_duplicate_match`** (L194-220): Character n-gram Jaccard duplicate detection with value-swap guard.

**`_scope_compatible`** (L169-177): Keeps semantic project scope separate from authorization namespace.

---

### 2.7 `relationships.py` — Entity relationships

**File:** `plugins/memory/holographic/relationships.py` (311 lines)

Namespace-scoped entity relationship service (Phase 5 of implementation plan).

**Critical design:** Entity ROWS are shared/global (`_resolve_entity` keys on name/alias only, never namespace), but relationship OWNERSHIP is namespace-scoped. Two chats resolving the same entity name to the same `entity_id` must not see each other's edges.

**Classes:** `RelationshipEdge`, `TraversalLimits` (max_depth=2, max_nodes=50, max_edges=200, deadline=2.0s), `TraversalResult`.

**Functions:**
- `upsert_relationship` / `remove_relationship` (L115-147): Namespace-scoped edge mutation
- `invalidate_for_forgotten_fact` / `mark_stale_for_superseded_fact` (L150-173): Called before/after fact mutations, never automatic
- `list_relationships` (L176-220): Lists edges scoped to namespace, with shared-memory allowlist reuse
- `traverse` (L223-311): Bounded BFS traversal with four limits (depth, nodes, edges, deadline), cycle-safe via visited set

**NOT wired into `get_tool_schemas()`/`handle_tool_call()`** — relationship mutation not exposed to model in this phase. No automatic relationship extraction.

---

### 2.8 `scope.py` — Namespace and access isolation

**File:** `plugins/memory/holographic/scope.py` (233 lines) — P0.4B implementation

**Classes:**
- `RetrievalScope` (frozen dataclass): namespace (never None, "" = default), shared_memory_categories, shared_relationship_types, source="provider". `is_cross_namespace=False`, `is_maintenance=False`. Rejects reserved namespaces.
- `MaintenanceScope(RetrievalScope)`: source="maintenance", `is_cross_namespace` when namespace=="", `is_maintenance=True`

**`resolve_scope(...)`** (L139-220): Resolves trusted scope from runtime identity + config, never caller input:
1. `profile_isolation` disabled → "" namespace
2. Non-multi-tenant platform → "" namespace
3. Multi-tenant without chat_id → RuntimeError (fail closed)
4. Multi-tenant with chat_id → `platform:chat_id[:thread_id]`, sanitized
5. `maintenance=True` → MaintenanceScope
6. Reserved-namespace collision → RuntimeError

**`_sanitize_namespace`** (L134-136): `[^A-Za-z0-9_.:-]` → `_`

**_MULTI_TENANT_PLATFORMS** = {telegram, discord, slack, whatsapp, homeassistant, signal} (L35-37)

**_RESERVED_NAMESPACES** = {"__shared__"} (L45)

---

### 2.9 `storage_policy.py` — Storage policies

**File:** `plugins/memory/holographic/storage_policy.py` (61 lines)

- `MAX_ATOMIC_FACT_CHARS = 8_192` (L10)
- `MAX_ATOMIC_FACT_UTF8_BYTES = 32_768` (L11)
- `AtomicFactValidationError(ValueError)` with `reason` code (L14-19)
- `validate_atomic_fact(content, field_name)` (L22-60): Type check, non-empty, UTF-8 valid, byte bound, char bound. Never shortens — rejects oversized content.
- `atomic_fact_problem(content)` (L63-68): Returns error message or None.

---

### 2.10 `maintenance.py` — Database maintenance

**File:** `plugins/memory/holographic/maintenance.py` (1003+ lines)

**Classes:** `MaintenanceError`, `MaintenanceLockError`, `MaintenanceResult` (ok, dry_run, operation, counts, exit_code), `RestoreMaintenanceResult`.

**`maintenance_lock(db_path, retries, retry_delay)`** (L151-197): fcntl-based exclusive cross-process lock per database file. Different profiles never contend.

**`_readonly_connection`** (L211-218): Opens DB with `mode=ro` URI — dry-runs structurally incapable of writing.

**`rebuild_vectors(db_path, dry_run, hrr_dim)`** (L237-305): Recomputes HRR vectors for all fact rows (active + superseded). Backup-before-apply. Idempotent.

**`rebuild_banks`** (L416-494): Rebuilds memory_bank vectors for active namespace/category pairs.

**`backfill_relationships`** (L542-600): Phase 6 backfill command — extracts relationships from existing facts.

**`restore`** (L845-1003): Restores from backup with extensive gating (`_compute_restore_gates` L786-842). Checks encryption, gateway process, schema compatibility, tombstone reconciliation.

**`verify`** (L1010-1021): Verifies backup integrity.

**`_diagnostic_summary`** (L685-690), `_count_diff` (L693-700), tombstone read helpers (L703-739).

---

### 2.11 `backup.py` — Backup and restore

**File:** `plugins/memory/holographic/backup.py` (692 lines)

**Classes:** `BackupInfo`, `VerifyResult`, `RestoreResult`.

**`create_backup`** (L65-114): Uses `sqlite3.Connection.backup()` online backup API (WAL-safe). Returns path, fact_count, checksum.

**`verify_backup`** (L117-152): Verifies backup integrity via PRAGMA integrity_check, foreign_key_check, row counts.

**`restore_backup`** (L422-656): Staging-based restore with validation (`_run_staging_validation` L178-257), bank reconciliation (`_reconcile_staging_banks` L301-372), WAL checkpoint, exclusive ownership check.

**`prune_backups`** (L659-692): Retention-based pruning.

Restore is **NOT** exposed as a model-callable `fact_store` action.

---

### 2.12 `diagnostics.py` — Observability and health checks

**File:** `plugins/memory/holographic/diagnostics.py` (610 lines)

**Classes:** `DiagnosticIssue`, `DiagnosticReport` (exit_code, to_dict).

**Checks:**
- `_check_tables_columns_indexes_triggers` (L154-176)
- `_check_integrity_and_fk` (L179-193)
- `_check_fts_parity` (L196-222): FTS5 row count vs facts table
- `_check_orphans` (L225-245): orphaned fact_entities, fact_sources
- `_check_relationship_orphans` (L248-272)
- `_check_evidence_orphans` / `_check_evidence_namespace_mismatch` (L275-312)
- `_check_unsupported_active_relationships` (L315-336)
- `_check_incorrect_relationship_confidence` (L339-367)
- `_check_supersession_chain` (L377-411)
- `_check_hrr_vectors_and_banks` (L414-467)
- `_check_status_and_trust` (L470-479)
- `_namespace_summary` (L482-505)

**`run_diagnostics`** (L508-610): Aggregates all checks, returns DiagnosticReport with exit code.

**`_namespace_digest`** (L134-144): SHA-1(namespace)[:12] — one-way digest used by telemetry and diagnostics to avoid leaking raw namespace strings.

---

### 2.13 `telemetry.py` — Retrieval telemetry

**File:** `plugins/memory/holographic/telemetry.py` (160 lines) — Phase 8, observation-only

**`record_retrieval_event(store, namespace, results, components, ...)`** (L95-139): Records one row per result in `retrieval_events` table, then prunes to retention. Components: fts_score, jaccard_score, hrr_score, temporal_multiplier, trust_multiplier, final_rank. Namespaced via `_namespace_digest`. Never writes prompts, fact content, entity names, chat IDs, or credentials.

**`find_latest_pending_event_id`** (L142-150): Links feedback to events.

**`record_feedback`** (L153-156): Sets helpful/unhelpful flag.

**`prune_old_events`** (L159-161): Retention-based pruning (default 1000 rows).

**Failure-swallowed:** Telemetry failures never propagate out of retrieval calls (`FactRetriever._record_telemetry` wraps in try/except).

---

### 2.14 `benchmark.py` — Read-only benchmarking

**File:** `plugins/memory/holographic/benchmark.py` (368 lines)

**`GoldCase` / `GoldSet`**: query → expected_fact_id mapping with namespace, category, min_trust.

**`build_fixture_db(gold_set, db_path, hrr_dim=64)`** (L138-154): Deterministic fixture DB (AUTOINCREMENT fact IDs in corpus order).

**`run_benchmark(db_path, gold_set_path, top_k, hrr_dim)`** (L293-368): Read-only benchmark. Snapshots `retrieval_count`/`updated_at`, restores in `finally` (net-zero DB mutation). Evaluates strategies: fts_only, jaccard_only, hrr_only, default. Temporal decay comparison (disabled vs 30-day half-life). Metrics: recall_at_1, recall_at_5, MRR, empty_result_rate, query_error_rate, namespace_leakage_count, p50/p95 latency. `count_namespace_leakage()` detects cross-namespace results.

---

### 2.15 `batch.py` — Transactional batch ingestion

**File:** `plugins/memory/holographic/batch.py` (348 lines) — Phase 4

**`ingest_candidates_batch(store, retriever, candidates, namespace, source, ...)`** (L219-348): Batches up to `MAX_BATCH_SIZE=500` candidates into one SQLite transaction. Every item goes through `consolidation.plan_candidate()` + `classify_and_apply()` — same decision logic as single-item `add_fact`. Atomic (all-or-nothing) or non-atomic (per-item commit). Dry-run support. `isolation_blocked` fail-closed. Per-item statuses: inserted/duplicate/superseded/forgotten/rejected/noop/failed.

**`SourceContext`** (L81-100): Provenance fields mirroring `_source()` for single-item calls.

**NOT wired into `get_tool_schemas()`/`handle_tool_call()`** — operator-only.

---

### 2.16 `viewer.py` — Read-only HTTP diagnostic viewer

**File:** `plugins/memory/holographic/viewer.py` (2116+ lines)

**`ViewerServer` / `create_server`** (L2062-2116): HTTP server with host/origin validation, loopback-only binding, per-request slot limiting.

**`_Handler`** (L1565-2059): HTTP request handler with API endpoints:
- `/api/namespaces`, `/api/overview`, `/api/facts`, `/api/fact_detail`, `/api/search`, `/api/entities`, `/api/entity_graph`, `/api/timeline`
- DELETE `/api/facts/{id}` (namespace-scoped, authorization-checked)

**`_ReadOnlyStoreView`** (L681-761): Read-only store facade for relationships.

**Security:** Non-loopback binding not supported, host/origin header validation, request target length limits, read-only by default, namespace-scoped access.

---

### 2.17 `plugin.yaml` — Provider registration, configuration, lifecycle

**File:** `plugins/memory/holographic/plugin.yaml` (5 lines)

```yaml
name: holographic
version: 0.1.0
description: "Holographic memory — local SQLite fact store with FTS5 search, trust scoring, and HRR-based compositional retrieval."
hooks:
  - on_session_end
```

Only declares `on_session_end` hook. No tool declarations in YAML — tools are discovered via `get_tool_schemas()`.

---

## 3. Data Model Summary

| Table | Purpose | Key Columns |
|-------|---------|-------------|
| `facts` | Primary fact storage | fact_id, content, category, tags, trust_score, namespace, status, hrr_vector (BLOB) |
| `facts_fts` | FTS5 full-text index | content (external content table) |
| `entities` | Entity resolution | entity_id, name, alias (global/shared, not namespace-scoped) |
| `fact_entities` | Fact-entity links | fact_id, entity_id |
| `fact_sources` | Provenance | fact_id, via, platform, chat_id, session_id, author |
| `forgotten_facts` | Tombstone tracking | fact_id, reason |
| `memory_banks` | HRR bank vectors | namespace, category, vector_blob |
| `entity_relationships` | Relationship edges | relationship_id, source/target_entity_id, type, namespace, strength, confidence |
| `relationship_evidence` | Evidence for edges | relationship_id, fact_id, weight |
| `retrieval_events` | Telemetry (content-free) | event_id, namespace_digest, fact_id, scores, final_rank |

**Indexes:** `idx_facts_namespace`, `idx_facts_content_namespace` (unique on content+namespace — PR 3 isolation)

**Storage bounds:** 8,192 chars / 32,768 UTF-8 bytes per atomic fact (`storage_policy.py`). HRR dim default 1024 (8 KB per vector blob). SNR warning when items > dim/4.

---

## 4. Integration with Hermes Agent

### 4.1 Provider lifecycle

1. **Discovery:** `plugins/memory/__init__.py` `_ProviderCollector` discovers `register()` from each memory provider submodule.
2. **Registration:** `holographic/__init__.py:register(ctx)` calls `ctx.register_memory_provider(HolographicMemoryProvider(config=_load_plugin_config()))`.
3. **Initialization:** `MemoryManager.add_provider()` indexes tool schemas (`fact_store`, `fact_feedback`) → provider routing map. `MemoryManager.initialize_all()` calls `provider.initialize(session_id, platform=..., chat_id=..., thread_id=..., user_id=..., agent_context=..., hermes_home=...)`.
4. **Identity propagation:** `run_agent.py:AIAgent.__init__` passes `chat_id`/`thread_id` to `_init_kwargs` when `self._chat_id` is set (L1105-1109). Gateway passes `source.chat_id`/`source.thread_id`. Without chat_id on multi-tenant platforms, the provider fails closed (`_isolation_blocked=True`).
5. **Shutdown:** `provider.shutdown()` (L1726-1741) closes the store connection.

### 4.2 Tool execution

1. `tool_executor.py:invoke_tool` / `execute_tool_calls_sequential` routes `fact_store`/`fact_feedback` to `memory_manager.handle_tool_call()`.
2. `MemoryManager.handle_tool_call()` looks up the provider from `_tool_to_provider` index and calls `provider.handle_tool_call(tool_name, args)`.
3. `HolographicMemoryProvider.handle_tool_call()` refreshes scope, checks isolation block, dispatches to `_handle_fact_store()` or `_handle_fact_feedback()`.
4. All mutation actions run inside `store.transaction()` + `defer_bank_rebuilds()` for atomicity.

### 4.3 Context injection

1. **Static (system prompt):** `AIAgent._build_system_prompt()` calls `memory_manager.build_system_prompt()` which calls each provider's `system_prompt_block()`. Result is appended to system prompt, snapshotted for attribution (`_holographic_static_memory_snapshot`, `_holographic_static_attribution`).
2. **Dynamic (per-turn recall):** `AIAgent.run_conversation()` calls `memory_manager.prefetch_all(_query)` before the tool loop (L5011-5013), caches result, and injects into the user message at API-call time (L5091-5107). Original `messages` array is never mutated. Attribution tracked via `_holographic_recall_attribution`.

### 4.4 Compression and recovery

- **Context compression:** `AIAgent._invalidate_system_prompt()` (L2618-2632) clears cached system prompt and holographic snapshot, forcing rebuild on next turn. Memory is reloaded from disk so rebuilt prompt captures session writes.
- **Recovery:** No checkpoint-based recovery specific to Holographic. The provider's fail-closed isolation and transactional writes (`transaction()` + `defer_bank_rebuilds()`) provide atomicity. Backup/restore via `backup.py` provides disaster recovery.
- **Persisted prompt boundary:** `run_conversation` L4850-4858 marks holographic state as unavailable at persisted-prompt boundaries.

---

## 5. Comparison Points with Context Mode Algorithms A–H

The reference document (`context_mode_algorithm_technical_guide.md`) describes 8 algorithms (A–H) from the Context Mode system. Below are the corresponding Holographic mechanisms for Stage 3 comparison:

| Context Mode Algorithm | Description | Holographic Equivalent | File(s) |
|------------------------|-------------|----------------------|---------|
| **A** Archive-before-reduction | Preserve full output, return compact pointer, explicit retrieval instruction | `on_memory_write()` mirrors Builtin writes into Holographic facts; `prefetch()` returns compact fact lines with `#` IDs as retrieval handles | `__init__.py:on_memory_write` L1510-1587, `prefetch` L1095-1164 |
| **B** Structural ingestion/chunking | Markdown/HTML/code-aware chunking at 4096-byte caps | `capture.extract_candidates()` sentence-level extraction; `storage_policy.validate_atomic_fact()` 8KB/32KB bounds (no splitting — rejects oversized) | `capture.py`, `storage_policy.py` |
| **C1** Porter BM25 + trigram FTS5 | Dual lexical indexes for exact symbols/hashes | `facts_fts` FTS5 table (porter tokenizer). No trigram index — single FTS5 table only | `store.py:_init_db`, `search_facts` |
| **C2** BM25/recency RRF | Reciprocal-rank fusion of relevance + recency | Weighted sum: `fts_weight*fts + jaccard_weight*jaccard + hrr_weight*hrr_sim`, then `* trust_score`, optional temporal decay | `retrieval.py:search` L133-162 |
| **D** Whole-chunk budgeted selection | Greedy knapsack by UTF-8 bytes, original order | `_apply_token_budget()` greedy admission by token estimate, keeps first fact, returns in candidate order | `__init__.py:_apply_token_budget` L1183-1208 |
| **E** Deterministic structured-shape digest | Statistical digest for logs/JSON | None — no shape digest or `jsonExtremes` equivalent | (absent) |
| **F** Weighted pinned state under 2 KB | Compaction state selection with recency/repetition/diversity | `prefetch()` candidate scoring with coverage, recency (repeat_turns), recallability filters; no weighted set-selection or 2 KB compact state | `__init__.py:prefetch`, `_scan_candidates` |
| **G** Prompt-triggered BM25 + MMR recall | Push relevant history after compaction | `prefetch()` runs on every user prompt (BM25 + Jaccard + HRR). No MMR — simple top-k with dedup via `_remember`/`_not_recent` | `__init__.py:prefetch`, `_scan_candidates` |
| **H** Set-based cleanup + deferred indexes | Bounded deletion, deferred index builds | `MemoryStore.transaction()` + `defer_bank_rebuilds()` (single rebuild per bank per batch); `maintenance.prune_backups`, `telemetry.prune_old_events` | `store.py` transaction/defer, `backup.py:prune_backups` |

**Key gaps relative to Context Mode (for Stage 3 evaluation):**
1. No trigram FTS5 index (only Porter FTS5) — substring search for code identifiers/paths not supported
2. No RRF — simple weighted sum instead of reciprocal-rank fusion
3. No MMR — no maximal marginal relevance for diversified recall
4. No structured shape digest — no `shapeDigest` for logs/JSON
5. No 2 KB compact state — no compaction/continuation mechanism
6. No archive-before-reduction for tool output — Holographic stores facts, not tool output archives
7. No set-based FTS cleanup — deletes are per-row, not set-based temp-table pattern
8. Facts are never split — oversized content is rejected, not chunked (unlike Context Mode's 4096-byte chunks)

**Shared strengths:**
- Both use SQLite FTS5 (Porter tokenizer)
- Both enforce namespace/session scoping before exposing results
- Both use bounded budgets for recall output
- Both have WAL mode, busy timeouts, transactional migrations
- Both treat archived data as untrusted evidence (recall firewall, write firewall)

---

## 6. Key Findings

### 6.1 Strengths
- **Fail-closed namespace isolation** (P0.4B): Multi-tenant platforms without chat identity are completely blocked — no silent cross-chat leakage. CLI/single-tenant unaffected.
- **Atomic fact bounds with clear rejection** (`storage_policy.py`): Oversized content is rejected, never silently truncated.
- **Observation-only telemetry** (Phase 8): Content-free, failure-swallowed, never adjusts weights at runtime.
- **Transactional batch ingestion** (Phase 4): Single SQLite transaction, all-or-nothing, with deferred bank rebuilds.
- **HRR graceful degradation**: Works with or without NumPy (keyword-only fallback).
- **Schema migration maturity**: Idempotent ALTER TABLE migrations, schema generation detection from introspection (not schema_metadata).

### 6.2 Gaps / Areas for Stage 3 Attention
- **No trigram index** — Context Mode's C1 dual-index not present
- **No RRF ranking** — Context Mode's C2 not present
- **No MMR diversified recall** — Context Mode's G not present
- **No shape digest** — Context Mode's E not present
- **No compact state / continuation** — Context Mode's F not present
- **Relationships not exposed to model** — Phase 5 deliberately excludes mutation tools
- **Auto-capture off by default** — `auto_capture=False` means no facts written unless explicitly enabled
- **Hybrid capture uses LLM on critical path** — bounded by timeout but still synchronous queue

### 6.3 Configuration surface (`plugins.hermes-memory-store`)
Keys include: `db_path`, `hrr_dim`, `hrr_weight`, `temporal_decay_half_life`, `min_trust_threshold`, `default_trust`, `auto_recall`, `recall_top_k`, `recall_max_tokens`, `recall_timeout_ms`, `auto_capture`, `consolidation_enabled`, `fuzzy_dedup_enabled`, `fuzzy_dedup_threshold`, `max_facts_per_turn`, `capture_timeout_ms`, `extraction_mode`, `hybrid_capture_timeout_ms`, `profile_isolation`, `shared_memory_enabled`, `shared_memory_categories`, `shared_relationship_types`, `diagnostics_enabled`, `backup_enabled`, `backup_retention`, `backup_interval_hours`, `retrieval_telemetry`, `retrieval_telemetry_retention`, `mirror_memory_writes`.

---

## 7. Evidence Index

| Area | File | Lines |
|------|------|-------|
| Provider registration | `__init__.py` | 2150-2152 |
| Plugin manifest | `plugin.yaml` | 1-5 |
| Config loading | `__init__.py` | 223-231 |
| Config schema | `__init__.py` | 705-876 |
| Provider init | `__init__.py` | 556-669 |
| Initialize + scope resolution | `__init__.py` | 878-968 |
| Namespace resolution | `__init__.py` | 1020-1045 |
| Scope resolver (trusted) | `scope.py` | 139-220 |
| System prompt block | `__init__.py` | 1051-1093 |
| Prefetch / recall | `__init__.py` | 1095-1164 |
| Sync turn / capture | `__init__.py` | 1234-1282 |
| Hybrid capture | `__init__.py` | 1284-1344 |
| Tool dispatch | `__init__.py` | 1485-1499 |
| Fact store actions | `__init__.py` | 1757-1882 |
| Memory write mirror | `__init__.py` | 1510-1587 |
| Storage policy | `storage_policy.py` | 1-68 |
| Store init + transactions | `store.py` | 362-469 |
| Schema init | `store.py` | 537-591 |
| Add fact | `store.py` | 1094-1153 |
| Search facts | `store.py` | 1155-1217 |
| Retrieval pipeline | `retrieval.py` | 73-210 |
| HRR encoding | `holographic.py` | 43-203 |
| Capture extraction | `capture.py` | 329-498 |
| JSON candidate validation | `capture.py` | 256-302 |
| Consolidation planning | `consolidation.py` | 257-402 |
| Relationships | `relationships.py` | 115-311 |
| Diagnostics | `diagnostics.py` | 134-610 |
| Telemetry | `telemetry.py` | 95-161 |
| Benchmark | `benchmark.py` | 138-368 |
| Batch ingestion | `batch.py` | 219-348 |
| Backup/restore | `backup.py` | 65-692 |
| Maintenance | `maintenance.py` | 95-1003 |
| Viewer | `viewer.py` | 1565-2116 |
| Integration (run_agent) | `run_agent.py` | 1105-1109, 5006-5107, 2390-2402, 2618-2632 |
| Integration (memory_manager) | `agent/memory_manager.py` | 111-130, 222-260 |
| Integration (tool_executor) | `agent/tool_executor.py` | 224-225, 777-782 |

---

## 8. Next Steps for Stage 3

This baseline is ready for algorithm-by-algorithm comparison with Context Mode. Recommended Stage 3 approach (per reference document section 12):
1. Map Holographic implementations **by behavior and call site** against Context Mode algorithms A–H (table in section 5 above)
2. Benchmark actual Holographic retrieval with a fixed gold set before altering ranking or indexes (`benchmark.py` provides the harness)
3. Create a gap matrix: already implemented / partial / absent / incompatible / not worth adding
4. Design only improvements with demonstrated quality or latency benefits, with rollback/feature flag and explicit authorization tests

**Evaluation corpus candidates** (from reference document section 12.1): natural-language preference/decision facts, Python tracebacks, path/code symbol queries, long repetitive logs, JSON arrays with rare outliers, stale/contradicted facts, cross-namespace attempts (must be zero leakage).
