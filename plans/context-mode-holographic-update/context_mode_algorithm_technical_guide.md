# Context Mode — Source-Level Algorithm Technical Guide

**Repository:** https://github.com/mksglu/context-mode  
**Pinned revision:** [`610cb0cc6b76fb51f4ef68fb482e75a6d93a1580`](https://github.com/mksglu/context-mode/tree/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580) (14 December 2026, 21:00:55 UTC)  
**Package version at inspected revision:** `2.2.20`  
**Scope:** Upstream algorithm research ONLY. **No Holographic implementation audit, compatibility finding, or code change is claimed here.**

## Executive summary

Context Mode primarily **virtualizes verbose agent tool output**. Rather than making a model consume everything returned by a tool, it routes or replaces eligible output, indexes its full content locally, returns a compact answer or pointer, and allows retrieval later. This is distinct from persistent semantic memory. Its key innovations are an **interception policy**, **structure-preserving chunking**, **dual lexical indexes**, **bounded output selection**, **structured-result reduction**, **event-journal-based compaction state**, **query-triggered recall**, and **source-preserving continuation**. The most important principle is *do not reduce content irreversibly before archiving it*.

The repository's README describes a local agent plugin and a **separate hosted Gateway product**. Do not attribute hosted cross-agent memory features to the local plugin. Reported token reductions are upstream benchmark claims, not independently reproduced results.

## 1. Architecture and control flow

```text
Agent request / tool call
    |
    +--> PreToolUse policy (allow / deny with exact ctx_* replacement)
    |       | user rules; URL / curl / build / oversize Read; adapter-specific capabilities
    |       v
    |    ctx_execute / ctx_batch / ctx_index --> local executor / importer
    |                                             --> chunk + persist + index
    |                                             --> select relevant whole chunks
    |
    +--> Eligible PostToolUse interception (where host adapter supports replacement)
            --> archive original output --> return short digest and source handle

SQLite project database
    events (journal) + sources + chunks (Porter FTS5) + chunks_tri (trigram FTS5)
                               + line_units (FTS5) + metadata
                 |
                 +--> ctx_search: scoped BM25 / ranked fusion / excerpts / ordered read
                 +--> ctx_resume: compact state or exact journal row
                 +--> user prompt: query-triggered historical recall after compaction
                 +--> stats / retention / purge / doctor
```

Host adapters do **not** all expose identical hook/replacement semantics. A portable implementation must feature-detect rather than presume interceptability. The code routes `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PreCompact`, and usage hooks through an adapter-specific dispatcher. Error paths often prioritize letting the host continue; this is *not* a security containment guarantee.

**Source:** [`hooks/dispatch.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/hooks/dispatch.ts), [`policy/decide.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/policy/decide.ts), [`adapters/table.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/adapters/table.ts).

## 2. Algorithm A — Interception and preservation

### 2.1 Routing decision

`PreToolUse` parses canonical tool arguments and applies user-denial rules and output-oriented heuristics; the details vary by tool and adapter. Examples include full-file reads above the configured cap, WebFetch, shell commands that appear to emit large responses (curl/wget), and build logs. A ranged read can pass because the agent has already selected a bounded slice. With replacement-capable hosts, a large command may run normally and then be replaced **after** execution; in other hosts a pre-execution redirect is used. The replacement notice names the exact `ctx_*` call necessary to retrieve details.

**Do not assume every oversized result is replaced.** Policies, exceptions, host capabilities, source persistence and tool types affect the path. At this revision, the ordinary overall reply cap is **16,384 bytes**, whereas some PostToolUse replacements are triggered at **4,096 bytes** and employ very short return budgets. They are different thresholds.

### 2.2 Archive-before-reduction invariant

For eligible large outputs:

1. Preserve original output or indexed chunks with a durable source ID / handle.
2. Compute the bounded model-visible summary or selection.
3. Supply an explicit retrieval instruction, usually `ctx_search` with a source handle.
4. Keep original exit status, error context and execution information in the journal wherever available.
5. If indexing fails, do not pretend a truncated output is fully recoverable.

`ctx_execute` runs a supplied script through a supported runtime and captures output, while `ctx_batch` runs shell commands in input order and indexes their outputs before selecting query-relevant material. These operations are **execution features**, not just memory/retrieval algorithms. Integrating their concepts into a different system does not require adopting unrestricted script execution.

**Sources:** [`policy/decide.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/policy/decide.ts), [`tools/execute.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/tools/execute.ts), [`tools/batch.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/tools/batch.ts), [`contracts/constants.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/contracts/constants.ts).

## 3. Algorithm B — Structural ingestion and chunking

`chunkText(text, kind, cap)` accepts Markdown, HTML, or ordinary text and emits ordered `Chunk`s, capped by **UTF-8 bytes**, by default **4,096** per chunk. Processing normalizes CRLF and leading BOM, forms blocks, merges them greedily, and splits oversized blocks at UTF-8 code point boundaries. Markdown preserves section headings as `title` metadata and aims to retain a whole fenced code block when it fits. For HTML, the parser identifies tag boundaries, handles raw script/style sections and creates structural blocks; readable HTML handling also separates a derived readable representation from original raw content. Blank-line text blocks are used for ordinary text. The method is not generic fixed-character slicing.

**Line-unit extension:** `buildUnits` emits per-nonblank-line recall units containing the line plus nearest indentation ancestors (e.g. parent JSON keys or a nested diagnostic). Ancestor copying is limited by both the recall budget and a factor of original source size, keeping index growth bounded approximately linearly. These units go into a separate FTS5 table and carry the original line ordinal.

**Trade-offs:** indentation is a heuristic, not a full JSON/AST parser; source positions and boundaries need rigorous tests across Unicode, deeply nested structures, minified JSON, code fences and malformed HTML.

**Sources:** [`index/chunk.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/chunk.ts), [`index/units.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/units.ts), [`index/html-text.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/html-text.ts).

## 4. Algorithm C — SQLite indexing and lexical retrieval

### 4.1 Physical index layout

- `events`: append-oriented history with session ID, worktree, agent, event kind, body, turn, byte counters and tool/status metadata.
- `sources`: the provenance and extent of each stored source (session, worktree, label, original byte count, chunk count, time, access time).
- `chunks`: FTS5 with `porter unicode61 remove_diacritics 2`, indexed `body` and `title`, plus **UNINDEXED** provenance fields.
- `chunks_tri`: **contentless** FTS5 trigram index, keyed by the **same rowid** as `chunks`, for substrings in code identifiers, filenames and paths.
- `chunks_vocab`: FTS5 vocabulary for spelling correction.
- `line_units`: Porter FTS5 units for targeted post-compaction recall.
- `meta`: operational metadata.

The schema is versioned and has evolved through **version 11** in this revision. Migration strategy is append-only version steps, with a special deferral mechanism for expensive index-building steps in time-sensitive hook paths. This is significant: adding an index can block a busy conversational agent even if it does not change semantics.

**Warning:** `UNINDEXED` columns are metadata columns, **not indexed filter keys**. A query that runs FTS matching broadly before session filtering may still touch data belonging to unrelated sessions. The upstream migration adding `sources.unit_lo` / `unit_hi` (v7) addresses recall query efficiency by bounding the unit-row range. A separate system must independently enforce its authorization scope before exposing results.

### 4.2 Porter/BM25 relevance

For lexical search, SQLite FTS5 provides `bm25` (lower values are better in SQLite's convention). The algorithm ranks indexed chunk body/title matches. The inspected source sets `TITLE_WEIGHT = 1.0`; this is a *measured choice*, not a generic recommendation to boost headings. It additionally tests whether each candidate satisfies the full query and prioritizes full matches.

For ordinary session/worktree scopes, the source uses negative BM25 as its sortable score and skips some full ranking window sorts. Project scope has a **reciprocal-rank fusion of two rankings over the Porter MATCH candidate set**:

\[
RRF(d)=\frac{1}{60+r_{bm25}(d)}+\frac{1}{60+r_{recency}(d)}.
\]

The second rank is **source recency**, not the trigram rank. The two lists (relevance rank and chronological rank) are generated before pagination. Final ordering also gives preference to current session/worktree, completeness and source/ordinal ordering.

### 4.3 Trigram search

Trigram FTS5 provides a secondary candidate path for substring-sensitive queries. The source ranks `chunks_tri` using `bm25(chunks_tri, ...)` and joins its rowids to the authoritative `chunks` and `sources` tables. The lexical and trigram candidate paths are reconciled in the search implementation. **Do not simplistically claim that the implementation uses RRF to combine Porter and trigram rankings:** the explicitly visible RRF SQL above instead combines relevance and recency for the Porter project ranking.

### 4.4 Query handling

`ctx_search` supports a scope (session, worktree, project), source labels or handles, multiple queries, limits/pagination and ordered reads. It can show source metadata when a query is blank, return a precise source in sequence when terms do not match, blend local memory-file search hits into content results, and offer typo correction using indexed terms. It prioritizes compact, no-duplicate snippets and a `More:` retrieval cursor. Excerpts are usually capped at **800 bytes**, with a separate allowance for whole fenced code blocks, and the relevance reply typically shows **five hits** (distinct from the page size used in other modes).

**Sources:** [`store/schema.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/schema.ts), [`store/fts.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/fts.ts), [`tools/search.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/tools/search.ts).

## 5. Algorithm D — Relevance-based output selection

`selectChunksInMemory` and its DB-backed variant score **all available chunks** with `rankTexts` (an FTS5-based in-memory BM25 path, using the same tokenizer as the persistent chunks table). Candidates are sorted by descending relevance, breaking ties in favor of later ordinal chunks. They are admitted greedily if their **entire UTF-8 byte size** fits the remaining response budget; items that do not fit are skipped, allowing smaller later items to fit. Finally selected chunks are returned in **original reading order**. If anything was omitted, the result contains a `ctx_search` continuation instruction.

Pseudocode:

```text
scores = FTS5_BM25(chunks, query)
priority = sort(scores descending, ordinal descending)
selected = []; used = 0
for chunk in priority:
    cost = utf8_bytes(chunk) + joining_delimiter_cost
    if used + cost <= budget: select chunk
    else: mark omitted
return sort(selected by ordinal), retrieval_pointer_if_omitted
```

This is a **relevance-first greedy knapsack heuristic**, not an optimal knapsack algorithm. It is attractive because it preserves source fidelity and avoids generating hallucinated summaries. Potential failure: an important 5 KB error trace may be skipped in favor of several less important 500-byte snippets; always preserve a lossless retrieval route.

**Source:** [`index/select.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/select.ts).

## 6. Algorithm E — Structured result shape detection

`shapeDigest` is not a generic LLM summarizer. It recognizes certain repeated structures and emits a small, deterministic statistical digest when confident. The source handles JSON arrays of objects and repeated text/log-line templates. Heuristics from code include:

- At least **20** rows/lines before structure statistics are considered reliable.
- A rarity threshold of **two occurrences** for uncommon values/units.
- A categorical cardinality threshold of **eight** distinct values.
- A dominant-value threshold of **90%**.
- A line-template similarity threshold of **0.5**, with caps on template/cluster complexity.
- An `jsonExtremes` path when the user asks about numerical extremes in a JSON key.

The system attempts to preserve rare or query-relevant rows, not just summarize common patterns. It returns `null` when the shape/query relationship is not strong enough. A shape digest is a supplementary preview: the original data remains indexed.

**Pitfall:** statistical rarity is not synonymous with operational importance. Security warnings, financial balances, transaction errors and unexpected zero values should receive domain-specific preservation rules rather than relying only on rarity detection.

**Source:** [`index/shape.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/shape.ts).

## 7. Algorithm F — Compact state selection

Context Mode maintains a structured **journal** of prompts, errors, file changes, decisions and indexed sources. Compaction reconstructs short, actionable state from those journal rows.

### 7.1 Candidate selection

`buildCandidates` considers: the latest request (pinned), unresolved failures (latest failing keyed error not superseded by success), the latest write to each changed path, latest decision per key, prior prompts and indexed sources. It suppresses duplicate or resolved states and caps candidate counts. Rows that are too large can be turned into references rather than cut.

### 7.2 Candidate importance score

For a candidate of type `t`, turn age `a`, and repeat count `n`:

\[
S(c) = \operatorname{round}\left(\frac{W_t \cdot D_{\min(a,127)}\cdot [1+\lfloor\log_2(\max(1,n))\rfloor]}{D_{scale}}\right)
\]

Weights in this revision are `toolerr=900`, `decision=700`, `prompt=500`, `edit=400`, `index=200`. The decay table approximates an age half-life of four turns. Repetition improves priority logarithmically. The latest user request is **pinned** by a separate rule, not simply assigned a high score.

### 7.3 Budget allocation

Within the **2,048-byte** compact-state budget, the selector reserves wrapper/pagination overhead, then greedily admits candidates by:

\[
priority(c)=\frac{S(c)\,0.7^{k_{section(c)}}}{bytes(c)}.
\]

Here `k_section` is the number of already selected candidates from that section. This reduces domination by a single kind of event. Tie breaks prefer more recent journal sequence numbers. Results are rendered in stable section/chronological order, and omitted material is linked through `more: ctx_search(...)`. Long lines are pointers (threshold `POINTER_MIN=640`) rather than irreversibly trimmed.

**Interpretation:** This is a heuristic weighted set-selection algorithm with recency, repetition, density and category-diversity controls, not semantic summarization. The 2 KB cap is bytes, not tokenizer tokens.

**Sources:** [`compaction/candidates.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/candidates.ts), [`compaction/score.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/score.ts), [`compaction/render.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/render.ts).

## 8. Algorithm G — Turn-boundary recall and diversity

After context compaction, simply leaving a search tool available may fail: the model cannot know what vanished. The upstream design therefore **pushes relevant historical material in response to a new user prompt**, where the adapter supports it.

`pickRecall` first excludes already-injected journal sequence IDs, cost rows and the exact current prompt. Then it runs in-memory FTS5/BM25 against previous journal-row text (`key`, `path`, `body`), applies a relevance floor, and inserts **whole rows only** until the recall budget is used. Remaining bytes can be filled by preindexed indentation-aware `line_units`.

For line units, `pickUnits` uses **maximal marginal relevance (MMR)** with the following normalized score:

\[
MMR(u)=0.7\frac{relevance(u)}{relevance(top)}-0.3\max_{v\in selected} Jaccard(words(u), words(v)).
\]

An already-seen unit is excluded, and a unit must fit whole within the byte budget. The selected unit text is labelled with its original source and line ordinal. Redundancy is token-set Jaccard similarity, *not* vector cosine similarity. This algorithm is especially interesting for high-volume diagnostic logs, though its relevance/duplicate heuristics must be evaluated on real data.

**Source:** [`compaction/recall.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/recall.ts), [`index/units.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/units.ts), [`hooks/dispatch.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/hooks/dispatch.ts).

## 9. Algorithm H — Retention, latency, and maintenance

The store uses WAL mode, busy timeouts, short indexed-write batches, transactional migration steps, and worker-deferred maintenance when an index build would otherwise slow a hook/tool response. The inspected HEAD is particularly instructive: commit `610cb0c` changed retention from **per-expired-source deletes** to **set-based deletes**. It first records expired/over-cap source IDs in a temp table, deletes matching chunks/trigram/line units with **one pass per table**, deletes `sources`, then drops the temp table. The commit message reports a prior worst case of 858 full scans / 12–18 minutes for 286 expired sources.

This is a general lesson: a correct FTS design can still degrade severely under deletion, schema migration and maintenance, and instrumentation must include p95/p99 write, query and cleanup timings. **An apparently harmless source deletion can become O(number of sources × FTS table size)** if performed naively.

**Sources:** [`store/cleanup.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/cleanup.ts), [`store/deferred.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/deferred.ts), [`store/schema.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/schema.ts), [HEAD commit](https://github.com/mksglu/context-mode/commit/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580).

## 10. Security and failure boundaries

The repository itself warns that the `ctx_execute` “sandbox” refers largely to **output isolation from the model**, not complete OS-level process isolation. Code may run as the current user with access to files and network, and static deny-rule inspection cannot prevent all dynamically constructed commands. URL ingestion includes network validation intended to reduce SSRF risk. Host-specific rules, operator approval and actual OS isolation remain essential.

For memory-system reuse, avoid executing archived code, indexing secrets, returning unauthorized source data or treating archived text as instructions. Namespace and authorization checks must be applied to **every** retrieval path (including source handles, fallback, ordered read, trigram and recall). An output archive should be classified as *untrusted evidence* and should not automatically become durable trusted facts.

**Sources:** [README security section](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/README.md#security-and-privacy), [`sandbox/fetch.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/sandbox/fetch.ts), [`policy/user-deny.ts`](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/policy/user-deny.ts).

## 11. Algorithm inventory for a *future* Holographic audit

These are **research hypotheses**, not an assertion that any capability is missing in Holographic:

| ID | Algorithm / mechanism | Potential benefit to test | Risk / cost | Audit's key question |
|---|---|---|---|---|
| A | Archive-before-reduction and source handles | Limit prompt bloat without evidence loss | DB growth / error handling | Are full tool outputs already archived elsewhere? |
| B | Markdown/HTML/code-aware chunking | Better source fidelity | Parsing complexity | What exact chunking/token limits exist? |
| C1 | Porter BM25 + trigram FTS5 | Exact symbols, hashes, filenames | Extra index size / writes | Are trigram and lexical recall already covered? |
| C2 | BM25/recency RRF | Retrieval relevance and freshness | Recency bias | How is present hybrid scoring calibrated? |
| D | Whole-chunk budgeted selection | No lossy mid-chunk clipping | Long critical chunk skipped | How are retrieval snippets truncated now? |
| E | Deterministic structured-shape digest | Compact logs/JSON without LLM | Rare != important | Does a domain-aware summary path exist? |
| F | Weighted pinned state under 2 KB | Continuation after compaction | Heuristic misses | Which existing Hermes context mechanism owns this? |
| G | Prompt-triggered BM25 + MMR line recall | Recover missing post-compaction evidence | Latency / redundancy | How are dynamic memory and tool evidence recalled? |
| H | Set-based cleanup and deferred indexes | Maintain low hook latency | Concurrency/migrations | Are FTS deletes and schema upgrades bounded? |

**Do not automatically combine every feature into the durable fact store.** Evaluate a plugin-level archival substore and retention separation if the later audit identifies a genuine gap. Shared SQLite/FTS5 technology is not proof that the same dataset, trust model or lifecycle should be used.

## 12. Proposed next-step audit methodology (NOT YET PERFORMED)

1. Freeze the Hermes fork's actual HEAD, confirm clean/dirty status, and inventory memory, compression, session and tool execution entry points.
2. Map existing implementations **by behavior and call site**, not by class name, against algorithms A–H above.
3. Benchmark actual Holographic retrieval with a fixed gold set before altering ranking or indexes.
4. Create a gap matrix: **already implemented / partial / absent / incompatible / not worth adding**.
5. Design only the improvements with demonstrated quality or latency benefits, adding rollback/feature flag and explicit authorization tests.

### Required evaluation corpus

Include (a) natural-language preference/decision facts, (b) Python tracebacks and pytest output, (c) path and code symbol queries, (d) Solidity selectors and EVM addresses, (e) long repetitive logs, (f) JSON arrays with rare outliers, (g) stale or contradicted facts, (h) cross-namespace attempts, (i) resume after compaction and (j) expired/deleted sources.

### Measurements

Use Recall@k / MRR / nDCG where applicable, exact-match source citation, cross-scope leakage count (must be zero), token/byte savings, complete task answer accuracy, added retrieval calls, p50/p95 retrieval/index/cleanup latency, DB/WAL growth, and correct behavior under failure. Every improvement must beat the baseline on the relevant corpus without regressing security.

## 13. Design cautions and conclusions

1. **The strongest generally reusable algorithm is preservation plus selective retrieval**, not a particular ranking formula.
2. **Dual FTS5 is valuable for technical identifiers**, but should be tested against existing retrieval rather than assumed superior.
3. **Do not confuse three different mechanisms:** retrieval ranking (BM25/RRF), compact-state selection (weighted density), and diversified recall (MMR).
4. **Do not confuse local plugin with hosted Gateway.** No hosted Gateway requirement should be inferred for a local Holographic design.
5. **Do not copy source blindly:** `package.json` declares **Elastic License 2.0**. Review licensing before redistribution/adaptation; general algorithms and independent implementations can be evaluated separately.
6. **The next step is a separate Holographic audit and gap analysis.** This guide intentionally stops before that comparison.

## Source index

- [Pinned GitHub revision](https://github.com/mksglu/context-mode/tree/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580)
- [README](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/README.md)
- [Architecture technical specification](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/docs/architecture/TECH-SPEC.md)
- [Schema](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/schema.ts)
- [FTS and rank SQL](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/fts.ts)
- [Search](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/tools/search.ts)
- [Chunking](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/chunk.ts)
- [Selection](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/select.ts)
- [Shape digest](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/index/shape.ts)
- [Compaction score](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/score.ts)
- [Compaction state rendering](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/render.ts)
- [Compaction recall/MMR](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/compaction/recall.ts)
- [Retention](https://github.com/mksglu/context-mode/blob/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/src/core/store/cleanup.ts)
- [Tests directory](https://github.com/mksglu/context-mode/tree/610cb0cc6b76fb51f4ef68fb482e75a6d93a1580/tests)
