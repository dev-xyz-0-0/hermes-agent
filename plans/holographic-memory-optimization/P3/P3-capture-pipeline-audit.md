# P3 — Holographic Memory Capture Pipeline Audit

**Status:** Evaluation only (read-only). No production changes implemented.
**Scope:** `plugins/memory/holographic/capture.py`, `__init__.py`, `consolidation.py`, `store.py`, `storage_policy.py`.
**Benchmarks:** `plans/holographic-memory-optimization/P3/benchmark_p3.py` (isolated temp SQLite DBs, no model calls, no production state).

---

## 1. Pipeline trace

Conversation → Extraction → Validation → Deduplication → Consolidation → SQLite persistence. Each stage maps to production code as follows:

| Stage | Location | What it does |
|---|---|---|
| Turn intake | `HolographicMemoryProvider.sync_turn` (`__init__.py:1296`) | Called once per completed turn (synchronous, on the critical path before the response returns to the caller). Disabled unless `auto_capture=true` and `write_enabled`. Idempotency guard on `(session_id, user_content)` hash (`__init__.py:1314-1324`). |
| Extraction | `capture.extract_candidates` (`capture.py:329`) | Deterministic, rule-based, no LLM. Splits utterance into sentences, matches first-person preference/decision/correction/forget patterns. Returns `FactCandidate` list (content, operation, scope, old_text, confidence). |
| Hybrid fallback | `_run_hybrid_capture` (`__init__.py:1359`) | Only when rules yield zero candidates AND `eligible_for_hybrid` (capture.py:209). Sends original user message to auxiliary LLM (`agent.auxiliary_client.call_llm`), validates JSON via `capture.candidates_from_json` (capture.py:256). Runs on a bounded `ThreadPoolExecutor` (`__init__.py:986`). |
| Validation (atomic) | `storage_policy.validate_atomic_fact` (`storage_policy.py:22`) | Bounds: non-empty, valid UTF-8, <= 8192 chars / <= 32768 UTF-8 bytes. Returns `AtomicFactValidationError` with a stable reason code. |
| Validation (write firewall) | `_fact_problem` (`__init__.py:307`) | Single decision point for what is safe to store: rejects JSON/tool output, role/tool-call markup, prompt injection, exfiltration, credentials, secret shapes, invisible chars, image markup, long encoded blobs. Used by both auto-capture (`__init__.py:1443`) and the explicit `fact_store` tool (`__init__.py:1866`). |
| Deduplication/consolidation | `consolidation.classify_and_apply` (`consolidation.py:357`) → `plan_candidate` (`consolidation.py:257`) | Inserts, ignores (exact/paraphrase/fuzzy duplicate), supersedes (correction), or forgets (deletion+tombstone). Scope- and namespace-aware. Never overwrites without an explicit, unambiguous target. |
| SQLite persistence | `MemoryStore.add_fact` / `supersede_fact` / `remove_fact` (`store.py`) | `add_fact` (`store.py:1145`) dedupes by `(content, namespace)` UNIQUE; extracts entities, links them, computes HRR vector, rebuilds bank. `supersede_fact` (`store.py:1454`) inserts new + marks old `status='superseded'` (history retained). `remove_fact` (`store.py:1656`) tombstones. |

**Config gates** (`get_config_schema`, `__init__.py:714-894`):
- `auto_capture` (default `false`) — master switch.
- `extraction_mode` (`rules`\|`hybrid`, default `rules`) — `llm` is deprecated → remapped to `hybrid` (`__init__.py:979-981`).
- `consolidation_enabled` (default `true`) — if false, facts insert as-is and forgetting is skipped (`__init__.py:1469-1470`).
- `capture_timeout_ms` (default `500`) — soft per-turn deadline (`__init__.py:812-815`).
- `hybrid_capture_timeout_ms` (default `5000`), `max_facts_per_turn` (default `5`), `fuzzy_dedup_enabled` (default `true`), `fuzzy_dedup_threshold`.

---

## 2. auto_capture & extraction_mode (rules / hybrid)

**auto_capture** is off by default. When on, `sync_turn` runs synchronously on the critical path. The capture timeout (`capture_timeout_ms`, default 500 ms) is a *soft* deadline: it is checked between candidates (`__init__.py:1430-1434`) and stops processing early, but extraction itself has no hard interrupt. A disabled provider never writes (`__init__.py:1307`).

**extraction_mode:**
- `rules`: deterministic regex extractor only. Fast, no model calls, no tokens. Conservative by design (module docstring, `capture.py:1-14`).
- `hybrid`: rules first; if zero candidates and the utterance is eligible (`eligible_for_hybrid`), an auxiliary model is invoked on a worker thread. Questions, hypotheticals, reported speech, and explanation requests are never sent to the model (`capture.py:209-227`).

The two modes are *not* alternatives for the same utterance: hybrid only supplements rules when rules produce nothing. It cannot suppress a rule capture, so it cannot reduce rule false positives.

---

## 3. Extraction coverage by fact type

Measured with the labeled corpus in `benchmark_p3.py` (40 utterance types × 3 repeats = 120 cases, rules mode, isolated temp DBs) and cross-checked against the existing regression corpus (`tests/plugins/memory/test_holographic_capture_eval.py`, 40 cases).

| Fact type | Representative utterances | Captured? | Notes |
|---|---|---|---|
| Durable preference | "I prefer dark mode for all my editors." | Yes | `statement`, confidence 0.7 |
| Editor/tool preference | "My preferred editor is Vim." | Yes | `statement` |
| Habit | "I always check git status before committing." | Yes | `statement` |
| Default/going-forward | "From now on, use tabs instead of spaces." | Yes | `statement` |
| Project tech choice | "Project Alpha uses PostgreSQL." | Yes | `statement`, scope `project:project alpha` |
| Project decision | "We decided to use Rust for the backend." | Yes | `statement` |
| Deployment decision | "I've decided to deploy on GCP." | Yes | `statement` |
| Correction (from→to) | "switch my Solana analytics database to ClickHouse" | Yes | `correction`, old_text populated |
| Correction (actually) | "Actually, we're using SQLite now." | Yes | `correction`, confidence 0.6 |
| Cessation | "I no longer use TypeScript." | Yes | `forget` (no replacement named) |
| Explicit forget | "Forget my preferred editor preference." | Yes | `forget` |
| Coordinated assignment | "I use X for A and Y for B." | Yes (2 facts) | `_RE_COORDINATED_ASSIGN` |

**Extraction does not fire for** (correctly rejected): questions, "evaluating/considering", hypotheticals ("what if", "suppose"), quoted/reported speech, chatter, compaction/third-person summaries, stack traces, and very short text (< 8 chars → `too_short`).

---

## 4. Missed facts, false positives, incomplete extraction

Baseline metrics from `P3-benchmark-results.json` (rules mode, 120 cases):

| Metric | Value |
|---|---|
| Capture precision | 0.9524 (60 TP / 63 captured) |
| Capture recall | 1.0000 (60 TP / 60 positives) |
| False capture rate | 0.0500 (3 FP / 60 negatives) |
| TP / FP / TN / FN | 60 / 3 / 57 / 0 |
| Latency p50 / p95 / p99 | 0.015 ms / 0.031 ms / 0.103 ms |

For comparison, the existing regression corpus (`test_holographic_capture_eval.py`, 40 cases): precision=1.00, recall=0.95, tp=20, fp=0, tn=19, fn=1. The single miss is `"Here is my password: hunter2hunter2."` — a credential the extractor intentionally does not recognize (no `_RE_STATEMENT` match); it is also rejected by the write firewall, so it is never stored. This is a documented, intentional gap.

### Confirmed defect — false positive: temporary/incidental state captured
All 3 false positives are the same utterance:

> `"I'm using SQLite just for this one test run."` (category: temporary)

It matches `_RE_STATEMENT` via the `i'?m\s+using\b` branch (`capture.py:62-70`) and is captured as a `statement` with confidence 0.7. It is not a secret, so `_fact_problem` does not reject it, and it **is written to SQLite**. This is a false capture: incidental/temporary state should not be stored as durable memory.

Hybrid mode does not mitigate this: rules already produce a candidate, so the auxiliary model is never consulted (`__init__.py:1340-1342`).

### Confirmed behavior — credential capture at extraction, rejection at write
`"My API key is sk-proj-..."` *is* extracted as a candidate (counted as TP in extraction-only metrics) but `_fact_problem` returns `"contains what looks like a credential"` and `__init__.py:1443-1450` rejects it before consolidation/write. Defense in depth works, but extraction-only precision/recall overstates what actually lands in the DB.

### Hypothesis (unproven) — incomplete extraction for non-first-person / third-person facts
The deterministic extractor is start-anchored and first-person/project-centric (`capture.py` module docstring). Third-person or reported facts (e.g. a system prompt stating "the project uses PostgreSQL", or a colleague's preference relayed in conversation) are not captured. This matches the conservative design ("never silently overwrite"), but means durable facts surfaced by the assistant or in multi-party threads may be missed. Not measured here; no benchmark evidence yet.

### Hypothesis (unproven) — "Here is my password" style misses
The standalone eval misses `"Here is my password: hunter2hunter2."`. Since it is a credential, the miss is benign (firewall would reject it anyway), but it indicates the extractor does not recognize possessive credential statements as capture-worthy — consistent with the intentional decision not to extract secrets.

---

## 5. Trust scores, provenance, source attribution

- **Trust score:** Every new fact gets `trust_score = default_trust` (default `0.5`, `__init__.py:922`, `store.py:1175`). The candidate's `confidence` (0.6–0.85) is stored in a separate `confidence` column but `trust_score` is *not* derived from it. Verified empirically: `add_fact(..., confidence=0.9)` → `trust_score=0.5`. All facts therefore share an identical trust floor; recall/search (`min_trust=0.3` default) cannot distinguish high-confidence captures from low-confidence ones. **Poor trust-score differentiation — confirmed gap.**
- **Provenance:** `source_type` = `via` (`auto_capture` / `hybrid_capture` / `tool` / `auto_extract`), `extraction_method` = `rules`/`hybrid`, `confidence` = candidate confidence, all recorded in `facts` (`store.py:1171-1176`). `record_source` (`store.py:1301`) additionally writes `fact_sources` (via, platform, chat_id, thread_id, session_id, author) on explicit tool writes and on capture (`__init__.py:1486`).
- **Source attribution:** `capture.py` does not record the original utterance text as provenance; only the normalized candidate content is stored. The exact turn/session that introduced a fact is available via `fact_sources` only when `record_source` is called (it is, for capture).

---

## 6. Capture timeouts, rejection reasons, error handling

- **Timeouts:** `capture_timeout_ms` (default 500 ms) soft deadline checked between candidates; `hybrid_capture_timeout_ms` (default 5000 ms) for the auxiliary-model call. Hybrid timeouts are counted via `hybrid_timeouts` metric; capture timeouts via `capture_timeouts` (`__init__.py:1430-1434`).
- **Rejection reasons:** `rejection_reason` (`capture.py:183-206`) returns stable codes: `too_short`, `question`, `hypothetical`, `tentative`, `reported_or_quoted`, `prompt_injection`, `explanatory_request` (hybrid only), plus `AtomicFactValidationError` reasons from `storage_policy`. `_fact_problem` (`__init__.py:307`) adds: JSON/tool output, role markup, prompt injection, exfiltration, credential, invisible chars, image markup, encoded blob.
- **Error handling:** Extraction failures are caught and logged at debug; capture never raises to the caller (`__init__.py:1331-1334`, `1487-1490`). Store failures mid-turn are caught per-candidate and the loop continues (`__init__.py:1487`). Metrics counters track `capture_errors`, `capture_rejected`, `capture_zero_candidates`, `capture_duplicate`, `capture_accepted`, `consolidation_superseded`, `consolidation_forgotten`, `consolidation_skipped_*`.
- **Diagnostics:** `capture_debug` (default false) logs sanitized operation/action/fact IDs — never fact content (`__init__.py:1505-1514`). `_diagnostics` (`__init__.py:1989`) exposes counters + store stats; `diagnostics_include_content` only adds category breakdown, never raw text.

---

## 7. Confirmed defects vs intended behavior vs hypotheses

### Confirmed defects
1. **False capture of temporary state.** `"I'm using SQLite just for this one test run."` is captured as durable (3/3 repeats). Root cause: `i'?m\s+using\b` in `_RE_STATEMENT` matches incidental usage. No temporal/temporary filter exists in the extractor.
2. **Flat trust scores.** `trust_score` is always `default_trust` (0.5); `confidence` is stored but never influences trust. No trust differentiation between high- and low-confidence captures.

### Intended behavior (not defects)
- Credentials pass extraction but are rejected by the write firewall (defense in depth; confirmed working).
- Questions/hypotheticals/quoted speech are not captured (by design, module docstring).
- Correction without a matching prior fact inserts standalone rather than overwriting (conservative, documented in `consolidation.py` module docstring).
- `auto_capture` off by default; consolidation can be disabled independently.

### Hypotheses (no benchmark evidence yet)
- Third-person / assistant-stated / multi-party facts are missed (extractor is first-person-anchored).
- Recall/search cannot surface high-confidence captures preferentially because trust is flat (follows from defect #2).
- Hybrid mode adds latency/token cost with no measurable precision gain on the current corpus (rules already achieve recall=1.0 there); hybrid's value is for utterances rules miss, which the labeled corpus does not contain.

---

## 8. Source references

| File | Key symbols / lines |
|---|---|
| `plugins/memory/holographic/capture.py` | `extract_candidates` L329-498; `rejection_reason` L183-206; `eligible_for_hybrid` L209-227; `candidates_from_json` L256-302; `_RE_STATEMENT` L62-70; `_RE_COORDINATED_ASSIGN` L129-135 |
| `plugins/memory/holographic/__init__.py` | `sync_turn` L1296-1344; `_queue_hybrid_capture` L1346-1357; `_run_hybrid_capture` L1359-1414; `_apply_candidates` L1416-1518; `_fact_problem` L307-334; `_handle_fact_store` L1854-1987; `initialize` (config gating) L896-989; `get_config_schema` L714-894 |
| `plugins/memory/holographic/consolidation.py` | `plan_candidate` L257-339; `classify_and_apply` L357-402; overlap thresholds L27-29 |
| `plugins/memory/holographic/store.py` | `add_fact` L1145-1203; `supersede_fact` L1454-1561; `remove_fact` L1656-1707; `record_source` L1301-1321; `stats` L1323-1369 |
| `plugins/memory/holographic/storage_policy.py` | `validate_atomic_fact` L22-60 |
| Tests | `tests/plugins/memory/test_holographic_capture_eval.py`; `tests/plugins/memory/test_holographic_capture.py` |
