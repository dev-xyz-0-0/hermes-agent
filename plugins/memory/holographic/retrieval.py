"""Hybrid keyword/BM25 retrieval for the memory store.

Ported from KIK memory_agent.py — combines FTS5 full-text search with
Jaccard similarity reranking and trust-weighted scoring.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .store import MemoryStore

from .scope import MaintenanceScope, RetrievalScope  # noqa: E402

# Superseded facts (replaced by a correction) are excluded from every normal
# retrieval path. They remain in the table for history queries only.
_ACTIVE_CLAUSE = "status != 'superseded'"

# The shared-memory namespace. Reserved — never assignable to an ordinary chat.
_DEFAULT_SHARED_NAMESPACE: str = "__shared__"

try:
    from . import holographic as hrr
    from . import telemetry as _telemetry
    from .scoring import ScoringEngine
    from .store import bank_name as _bank_name
except ImportError:
    import holographic as hrr  # type: ignore[no-redef]
    import telemetry as _telemetry  # type: ignore[no-redef]
    from scoring import ScoringEngine  # type: ignore[no-redef]
    from store import bank_name as _bank_name  # type: ignore[no-redef]


class FactRetriever:
    """Multi-strategy fact retrieval with trust-weighted scoring."""

    def __init__(
        self,
        store: MemoryStore,
        temporal_decay_half_life: int = 0,  # days, 0 = disabled
        fts_weight: float = 0.4,
        jaccard_weight: float = 0.3,
        hrr_weight: float = 0.3,
        hrr_dim: int = 1024,
        telemetry_enabled: bool = False,
        telemetry_retention: int = _telemetry.DEFAULT_RETENTION,
        use_trigram: bool = False,  # Phase 4.1: optional trigram FTS5 candidate source
        separated_ranking_enabled: bool = False,  # P1.4B: separated scoring gate
    ):
        self.store = store
        self.half_life = temporal_decay_half_life
        self.hrr_dim = hrr_dim
        # Phase 8 — optional, bounded, content-free retrieval telemetry.
        # Off by default; see telemetry.py's module docstring for the full
        # schema/privacy rationale and FactRetriever._record_telemetry for
        # the failure-swallowing guarantee.
        self.telemetry_enabled = telemetry_enabled
        # Phase 4.1 — trigram FTS5 candidate generation. Default OFF so the
        # existing hybrid FTS5 + Jaccard + HRR + trust pipeline is unchanged.
        # When ON, partial-identifier queries get an additional candidate
        # source; ranking still goes through the existing weighted + trust
        # pipeline (trigram is candidate generation only, not a ranking boost).
        self.use_trigram = use_trigram
        self.telemetry_retention = telemetry_retention
        # P1.4B — separated scoring engine. Always instantiated for shadow
        # ranking; only affects the returned `score` when the gate is on.
        self.separated_ranking_enabled = separated_ranking_enabled
        self._scoring_engine = ScoringEngine()

        # Auto-redistribute weights if numpy unavailable
        if hrr_weight > 0 and not hrr._HAS_NUMPY:
            fts_weight = 0.6
            jaccard_weight = 0.4
            hrr_weight = 0.0

        self.fts_weight = fts_weight
        self.jaccard_weight = jaccard_weight
        self.hrr_weight = hrr_weight

    def search(
        self,
        query: str,
        category: str | None = None,
        min_trust: float = 0.3,
        limit: int = 10,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
    ) -> list[dict]:
        """Hybrid search: FTS5 candidates → Jaccard rerank → trust weighting.

        Pipeline:
        1. FTS5 search: Get limit*3 candidates from SQLite full-text search
        2. Jaccard boost: Token overlap between query and fact content
        3. Trust weighting: final_score = relevance * trust_score
        4. Temporal decay (optional): decay = 0.5^(age_days / half_life)

        Either ``scope`` (a trusted :class:`RetrievalScope`) or an explicit
        ``namespace`` string must be provided. ``namespace=None`` without a
        scope is rejected — it is never interpreted as unrestricted access.

        Returns list of dicts with fact data + 'score' field, sorted by score desc.
        """
        # Resolve namespace and shared-category restrictions from scope or
        # legacy namespace fallback. One immutable namespace per operation.
        resolved_namespace, shared_categories = self._resolve_scope_params(namespace, scope, operation="search")

        # Stage 1: Get FTS5 candidates from the primary namespace (candidate
        # generation happens BEFORE ranking and result limits — the namespace
        # filter is in the WHERE clause, not a post-filter).
        candidates = self._fts_candidates(query, category, min_trust, limit * 3, resolved_namespace)

        # Stage 1a: Optional trigram FTS5 candidates for partial-identifier
        # lookup (hashes, addresses, selectors, path fragments). Candidate
        # generation only — ranking still goes through the existing Jaccard
        # + trust + HRR pipeline. Trigram is never an uncalibrated additive
        # boost; it simply expands the candidate set so partial matches can
        # be reranked like any other candidate.
        if self.use_trigram:
            tri_candidates = self._trigram_candidates(query, category, min_trust, limit * 3, resolved_namespace)
            # Merge: union by fact_id, FTS5 rank takes precedence when a fact
            # is found by both sources.
            seen_ids = {c["fact_id"] for c in candidates}
            for tri in tri_candidates:
                if tri["fact_id"] not in seen_ids:
                    candidates.append(tri)
                    seen_ids.add(tri["fact_id"])

        # Stage 1b: Shared memory — also search the shared namespace, but only
        # return facts whose category is in the scope's shared allowlist. This
        # restriction is applied during candidate generation, before ranking.
        if shared_categories:
            shared_candidates = self._fts_candidates(query, None, min_trust, limit * 3, _DEFAULT_SHARED_NAMESPACE)
            shared_candidates = [f for f in shared_candidates if f.get("category") in shared_categories]
            candidates.extend(shared_candidates)

        if not candidates:
            return []

        # Stage 2: Rerank with Jaccard + trust + optional decay
        query_tokens = self._tokenize(query)
        scored = []
        # Phase 8 telemetry: per-fact component breakdown, keyed by fact_id,
        # captured here (where every component is actually computed) rather
        # than reconstructed later from the combined `score`.
        telemetry_components: dict[int, dict] = {}

        for fact in candidates:
            content_tokens = self._tokenize(fact["content"])
            tag_tokens = self._tokenize(fact.get("tags", ""))
            all_tokens = content_tokens | tag_tokens

            jaccard = self._jaccard_similarity(query_tokens, all_tokens)
            fts_score = fact.get("fts_rank", 0.0)

            # HRR similarity
            if self.hrr_weight > 0 and fact.get("hrr_vector"):
                fact_vec = hrr.bytes_to_phases(fact["hrr_vector"])
                query_vec = hrr.encode_text(query, self.hrr_dim)
                hrr_sim = (hrr.similarity(query_vec, fact_vec) + 1.0) / 2.0  # shift to [0,1]
            else:
                hrr_sim = 0.5  # neutral

            # Combine FTS5 + Jaccard + HRR
            relevance = self.fts_weight * fts_score + self.jaccard_weight * jaccard + self.hrr_weight * hrr_sim

            # P1.4B — separated scoring (gated). When disabled, score = relevance *
            # trust_score (legacy, byte-for-byte identical). When enabled,
            # score = relevance * trust * usefulness * freshness * importance.
            # Shadow scoring components are always computed for telemetry.
            scoring = self._scoring_engine.score_fact(
                relevance=relevance,
                fact=fact,
                separated=self.separated_ranking_enabled,
            )
            trust_multiplier = scoring["trust"]
            score = scoring["combined"]

            # Optional temporal decay (applies to both legacy and separated)
            temporal_multiplier = 1.0
            if self.half_life > 0:
                temporal_multiplier = self._temporal_decay(fact.get("updated_at") or fact.get("created_at"))
                score *= temporal_multiplier

            fact["score"] = score
            telemetry_components[fact["fact_id"]] = {
                "fts_score": fts_score,
                "jaccard_score": jaccard,
                "hrr_score": hrr_sim,
                "temporal_multiplier": temporal_multiplier,
                "trust_multiplier": trust_multiplier,
                # P1.4B shadow ranking components (observation-only)
                "usefulness": scoring["usefulness"],
                "freshness": scoring["freshness"],
                "importance": scoring["importance"],
                "separated_score": scoring["combined"],
            }
            scored.append(fact)

        # Sort by score descending, return top limit
        scored.sort(key=lambda x: x["score"], reverse=True)
        results = scored[:limit]

        # Increment retrieval_count for returned facts (fixes #17899).
        # Must hold the store's lock — this mutates+commits the SAME
        # connection concurrent callers (e.g. parallel capture threads also
        # calling search() via consolidation's dedup lookup) may be using
        # at the same moment; unguarded, this raced under PR 3's concurrency
        # test ("cannot commit - no transaction is active").
        if results:
            try:
                # Non-blocking lock acquisition with a short timeout so that
                # lock contention from another thread cannot block prefetch
                # beyond the configured recall deadline (P0.5C). The
                # retrieval_count bump is non-critical telemetry — skipping it
                # under contention is safe.
                acquired = self.store._lock.acquire(timeout=0.010)
                if acquired:
                    try:
                        ids = [r["fact_id"] for r in results]
                        placeholders = ",".join("?" * len(ids))
                        self.store._conn.execute(
                            f"UPDATE facts SET retrieval_count = retrieval_count + 1 WHERE fact_id IN ({placeholders})",
                            ids,
                        )
                        # Defer to an enclosing `transaction()` block (Phase 4
                        # batch ingestion) if one is open, instead of committing
                        # this counter bump ahead of/independent from it.
                        self.store._maybe_commit()
                    finally:
                        self.store._lock.release()
                else:
                    logger.debug(
                        "Store lock contended — skipping retrieval_count increment for %d facts",
                        len(results),
                    )
            except Exception:
                logger.debug("Failed to increment retrieval_count", exc_info=True)

        # Strip raw HRR bytes — callers expect JSON-serializable dicts
        for fact in results:
            fact.pop("hrr_vector", None)

        # Phase 8 telemetry: best-effort, observation-only, never allowed to
        # affect what this call returns — see telemetry.py's module
        # docstring and _record_telemetry below.
        if self.telemetry_enabled and results:
            self._record_telemetry(results, telemetry_components, resolved_namespace)

        return results

    def _resolve_scope_params(
        self,
        namespace: str | None,
        scope: RetrievalScope | None,
        operation: str = "retrieval",
    ) -> tuple[str, frozenset[str]]:
        """Resolve the namespace and shared-category restrictions for a
        retrieval operation.

        Exactly one source of truth is used:
        - If ``scope`` is provided, it wins. MaintenanceScope is rejected
          for ordinary retrieval (privilege escalation).
        - If ``scope`` is None, ``namespace`` is resolved directly: None and
          empty both mean the default namespace — never unrestricted access.

        Returns (resolved_namespace, shared_categories).
        """
        if scope is not None:
            if isinstance(scope, MaintenanceScope):
                raise ValueError(
                    f"MaintenanceScope cannot be used for ordinary FactRetriever.{operation}(). "
                    "Use a RetrievalScope resolved from trusted runtime identity instead."
                )
            return scope.namespace, scope.shared_memory_categories

        # scope is None: namespace is required — None is not interpreted as
        # unrestricted cross-namespace access.
        if namespace is None:
            raise ValueError(
                f"FactRetriever.{operation}() requires a namespace or "
                "RetrievalScope. namespace=None is not interpreted as "
                "unrestricted access."
            )
        resolved = namespace or ""
        return resolved, frozenset()

    def _record_telemetry(self, results: list[dict], components: dict, namespace: str | None) -> None:
        """Write retrieval telemetry for `results`, swallowing any failure.

        Called only after `results` is fully computed and already safe to
        return, so a telemetry write failure (DB locked, disk full, a bug in
        telemetry.py, anything) can never change or block the caller's
        result. This is the one enforcement point for that guarantee —
        every call site just needs `telemetry_enabled` to gate it.
        """
        try:
            _telemetry.record_retrieval_event(
                self.store,
                namespace=namespace or "",
                results=results,
                components=components,
                retention=self.telemetry_retention,
            )
        except Exception:
            logger.debug("Holographic retrieval telemetry write failed", exc_info=True)

    def probe(
        self,
        entity: str,
        category: str | None = None,
        limit: int = 10,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
    ) -> list[dict]:
        """Compositional entity query using HRR algebra.

        Unbinds entity from memory bank to extract associated content.
        This is NOT keyword search — it uses algebraic structure to find facts
        where the entity plays a structural role.

        Either ``scope`` or an explicit ``namespace`` must be provided.
        Falls back to FTS5 search if numpy unavailable.
        """
        # Resolve namespace from scope or legacy fallback — one immutable
        # namespace per operation, applied during candidate generation.
        resolved_namespace, _ = self._resolve_scope_params(namespace, scope, operation="probe")

        if not hrr._HAS_NUMPY:
            # Fallback to keyword search on entity name
            return self.search(entity, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        conn = self.store._conn

        # Encode entity as role-bound vector
        role_entity = hrr.encode_atom("__hrr_role_entity__", self.hrr_dim)
        entity_vec = hrr.encode_atom(entity.lower(), self.hrr_dim)
        probe_key = hrr.bind(entity_vec, role_entity)

        # Try the category-specific bank first, then fall back to per-fact
        # scoring. Phase 2: banks are namespace-specific (see
        # store.bank_name()), so the bank lookup key always includes the
        # caller's namespace ("" for unscoped/CLI). A scoped caller
        # (namespace not None, i.e. not "") NEVER falls back to or is served
        # by the unscoped/legacy global `cat:<category>` bank — if no
        # namespace-specific bank exists yet, this skips straight to the
        # per-fact scoring below, which IS namespace-filterable and safe.
        if category:
            name = _bank_name(resolved_namespace or "", category)
            with self.store._lock:
                bank_row = conn.execute(
                    "SELECT vector FROM memory_banks WHERE bank_name = ?",
                    (name,),
                ).fetchone()
            if bank_row:
                bank_vec = hrr.bytes_to_phases(bank_row["vector"])
                extracted = hrr.unbind(bank_vec, probe_key)
                # Use extracted signal to score individual facts, scoped to
                # the same namespace the bank itself was built from.
                return self._score_facts_by_vector(extracted, category=category, limit=limit, namespace=resolved_namespace)

        # Score against individual fact vectors directly
        where = "WHERE hrr_vector IS NOT NULL AND " + _ACTIVE_CLAUSE
        params: list = []
        if category:
            where += " AND category = ?"
            params.append(category)
        if resolved_namespace is not None:
            where += " AND namespace = ?"
            params.append(resolved_namespace)

        with self.store._lock:
            rows = conn.execute(
                f"""
                SELECT fact_id, content, category, tags, trust_score,
                       retrieval_count, helpful_count, created_at, updated_at,
                       hrr_vector
                FROM facts
                {where}
                """,
                params,
            ).fetchall()

        if not rows:
            # Final fallback: keyword search
            return self.search(entity, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        scored = []
        for row in rows:
            fact = dict(row)
            fact_vec = hrr.bytes_to_phases(fact.pop("hrr_vector"))
            # Unbind probe key from fact to see if entity is structurally present
            residual = hrr.unbind(fact_vec, probe_key)
            # Compare residual against content signal
            role_content = hrr.encode_atom("__hrr_role_content__", self.hrr_dim)
            content_vec = hrr.bind(hrr.encode_text(fact["content"], self.hrr_dim), role_content)
            sim = hrr.similarity(residual, content_vec)
            fact["score"] = (sim + 1.0) / 2.0 * fact["trust_score"]
            scored.append(fact)

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    def related(
        self,
        entity: str,
        category: str | None = None,
        limit: int = 10,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
    ) -> list[dict]:
        """Discover facts that share structural connections with an entity.

        Unlike probe (which finds facts *about* an entity), related finds
        facts that are connected through shared context — e.g., other entities
        mentioned alongside this one, or content that overlaps structurally.

        Either ``scope`` or an explicit ``namespace`` must be provided.
        Falls back to FTS5 search if numpy unavailable.
        """
        resolved_namespace, _ = self._resolve_scope_params(namespace, scope, operation="related")

        if not hrr._HAS_NUMPY:
            return self.search(entity, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        conn = self.store._conn

        # Encode entity as a bare atom (not role-bound — we want ANY structural match)
        entity_vec = hrr.encode_atom(entity.lower(), self.hrr_dim)

        # Get all facts with vectors
        where = "WHERE hrr_vector IS NOT NULL AND " + _ACTIVE_CLAUSE
        params: list = []
        if category:
            where += " AND category = ?"
            params.append(category)
        if resolved_namespace is not None:
            where += " AND namespace = ?"
            params.append(resolved_namespace)

        with self.store._lock:
            rows = conn.execute(
                f"""
                SELECT fact_id, content, category, tags, trust_score,
                       retrieval_count, helpful_count, created_at, updated_at,
                       hrr_vector
                FROM facts
                {where}
                """,
                params,
            ).fetchall()

        if not rows:
            return self.search(entity, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        # Score each fact by how much the entity's atom appears in its vector
        # This catches both role-bound entity matches AND content word matches
        scored = []
        for row in rows:
            fact = dict(row)
            fact_vec = hrr.bytes_to_phases(fact.pop("hrr_vector"))

            # Check structural similarity: unbind entity from fact
            residual = hrr.unbind(fact_vec, entity_vec)
            # A high-similarity residual to ANY known role vector means this entity
            # plays a structural role in the fact
            role_entity = hrr.encode_atom("__hrr_role_entity__", self.hrr_dim)
            role_content = hrr.encode_atom("__hrr_role_content__", self.hrr_dim)

            entity_role_sim = hrr.similarity(residual, role_entity)
            content_role_sim = hrr.similarity(residual, role_content)
            # Take the max — entity could appear in either role
            best_sim = max(entity_role_sim, content_role_sim)

            fact["score"] = (best_sim + 1.0) / 2.0 * fact["trust_score"]
            scored.append(fact)

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    def reason(
        self,
        entities: list[str],
        category: str | None = None,
        limit: int = 10,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
    ) -> list[dict]:
        """Multi-entity compositional query — vector-space JOIN.

        Given multiple entities, algebraically intersects their structural
        connections to find facts related to ALL of them simultaneously.
        This is compositional reasoning that no embedding DB can do.

        Example: reason(["peppi", "backend"]) finds facts where peppi AND
        backend both play structural roles — without keyword matching.

        Either ``scope`` or an explicit ``namespace`` must be provided.
        Falls back to FTS5 search if numpy unavailable.
        """
        resolved_namespace, _ = self._resolve_scope_params(namespace, scope, operation="reason")

        if not hrr._HAS_NUMPY or not entities:
            # Fallback: search with all entities as keywords
            query = " ".join(entities)
            return self.search(query, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        conn = self.store._conn
        role_entity = hrr.encode_atom("__hrr_role_entity__", self.hrr_dim)

        # For each entity, compute what the bank "remembers" about it
        # by unbinding entity+role from each fact vector
        entity_residuals = []
        for entity in entities:
            entity_vec = hrr.encode_atom(entity.lower(), self.hrr_dim)
            probe_key = hrr.bind(entity_vec, role_entity)
            entity_residuals.append(probe_key)

        # Get all facts with vectors
        where = "WHERE hrr_vector IS NOT NULL AND " + _ACTIVE_CLAUSE
        params: list = []
        if category:
            where += " AND category = ?"
            params.append(category)
        if resolved_namespace is not None:
            where += " AND namespace = ?"
            params.append(resolved_namespace)

        with self.store._lock:
            rows = conn.execute(
                f"""
                SELECT fact_id, content, category, tags, trust_score,
                       retrieval_count, helpful_count, created_at, updated_at,
                       hrr_vector
                FROM facts
                {where}
                """,
                params,
            ).fetchall()

        if not rows:
            query = " ".join(entities)
            return self.search(query, category=category, limit=limit, namespace=resolved_namespace, scope=scope)

        # Score each fact by how much EACH entity is structurally present.
        # A fact scores high only if ALL entities have structural presence
        # (AND semantics via min, vs OR which would use mean/max).
        role_content = hrr.encode_atom("__hrr_role_content__", self.hrr_dim)

        scored = []
        for row in rows:
            fact = dict(row)
            fact_vec = hrr.bytes_to_phases(fact.pop("hrr_vector"))

            entity_scores = []
            for probe_key in entity_residuals:
                residual = hrr.unbind(fact_vec, probe_key)
                sim = hrr.similarity(residual, role_content)
                entity_scores.append(sim)

            min_sim = min(entity_scores)
            fact["score"] = (min_sim + 1.0) / 2.0 * fact["trust_score"]
            scored.append(fact)

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    def contradict(
        self,
        category: str | None = None,
        threshold: float = 0.3,
        limit: int = 10,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
    ) -> list[dict]:
        """Find potentially contradictory facts via entity overlap + content divergence.

        Two facts contradict when they share entities (same subject) but have
        low content-vector similarity (different claims). This is automated
        memory hygiene — no other memory system does this.

        Either ``scope`` or an explicit ``namespace`` must be provided.
        Returns pairs of facts with a contradiction score.
        Falls back to empty list if numpy unavailable.
        """
        resolved_namespace, _ = self._resolve_scope_params(namespace, scope, operation="contradict")

        if not hrr._HAS_NUMPY:
            return []

        conn = self.store._conn

        # Get all facts with vectors and their linked entities
        where = "WHERE f.hrr_vector IS NOT NULL AND f." + _ACTIVE_CLAUSE
        params: list = []
        if category:
            where += " AND f.category = ?"
            params.append(category)
        if resolved_namespace is not None:
            where += " AND f.namespace = ?"
            params.append(resolved_namespace)

        with self.store._lock:
            rows = conn.execute(
                f"""
                SELECT f.fact_id, f.content, f.category, f.tags, f.trust_score,
                       f.created_at, f.updated_at, f.hrr_vector
                FROM facts f
                {where}
                """,
                params,
            ).fetchall()

        if len(rows) < 2:
            return []

        # Guard against O(n²) explosion on large fact stores.
        # At 500 facts, that's ~125K comparisons — acceptable.
        # Above that, only check the most recently updated facts.
        _MAX_CONTRADICT_FACTS = 500
        if len(rows) > _MAX_CONTRADICT_FACTS:
            rows = sorted(rows, key=lambda r: r["updated_at"] or r["created_at"], reverse=True)
            rows = rows[:_MAX_CONTRADICT_FACTS]

        # Build entity sets per fact
        fact_entities: dict[int, set[str]] = {}
        for row in rows:
            fid = row["fact_id"]
            with self.store._lock:
                entity_rows = conn.execute(
                    """
                    SELECT e.name FROM entities e
                    JOIN fact_entities fe ON fe.entity_id = e.entity_id
                    WHERE fe.fact_id = ?
                    """,
                    (fid,),
                ).fetchall()
            fact_entities[fid] = {r["name"].lower() for r in entity_rows}

        # Compare all pairs: high entity overlap + low content similarity = contradiction
        facts = [dict(r) for r in rows]
        contradictions = []

        for i in range(len(facts)):
            for j in range(i + 1, len(facts)):
                f1, f2 = facts[i], facts[j]
                ents1 = fact_entities.get(f1["fact_id"], set())
                ents2 = fact_entities.get(f2["fact_id"], set())

                if not ents1 or not ents2:
                    continue

                # Entity overlap (Jaccard)
                entity_overlap = len(ents1 & ents2) / len(ents1 | ents2) if (ents1 | ents2) else 0.0

                if entity_overlap < 0.3:
                    continue  # Not enough entity overlap to be contradictory

                # Content similarity via HRR vectors
                v1 = hrr.bytes_to_phases(f1["hrr_vector"])
                v2 = hrr.bytes_to_phases(f2["hrr_vector"])
                content_sim = hrr.similarity(v1, v2)

                # High entity overlap + low content similarity = potential contradiction
                # contradiction_score: higher = more contradictory
                contradiction_score = entity_overlap * (1.0 - (content_sim + 1.0) / 2.0)

                if contradiction_score >= threshold:
                    # Strip hrr_vector from output (not JSON serializable)
                    f1_clean = {k: v for k, v in f1.items() if k != "hrr_vector"}
                    f2_clean = {k: v for k, v in f2.items() if k != "hrr_vector"}
                    contradictions.append(
                        {
                            "fact_a": f1_clean,
                            "fact_b": f2_clean,
                            "entity_overlap": round(entity_overlap, 3),
                            "content_similarity": round(content_sim, 3),
                            "contradiction_score": round(contradiction_score, 3),
                            "shared_entities": sorted(ents1 & ents2),
                        }
                    )

        contradictions.sort(key=lambda x: x["contradiction_score"], reverse=True)
        return contradictions[:limit]

    def _score_facts_by_vector(
        self,
        target_vec: "np.ndarray",
        category: str | None = None,
        limit: int = 10,
        namespace: str | None = None,
    ) -> list[dict]:
        """Score facts by similarity to a target vector."""
        conn = self.store._conn

        where = "WHERE hrr_vector IS NOT NULL AND " + _ACTIVE_CLAUSE
        params: list = []
        if category:
            where += " AND category = ?"
            params.append(category)
        if namespace is not None:
            where += " AND namespace = ?"
            params.append(namespace)

        with self.store._lock:
            rows = conn.execute(
                f"""
                SELECT fact_id, content, category, tags, trust_score,
                       retrieval_count, helpful_count, created_at, updated_at,
                       hrr_vector
                FROM facts
                {where}
                """,
                params,
            ).fetchall()

        scored = []
        for row in rows:
            fact = dict(row)
            fact_vec = hrr.bytes_to_phases(fact.pop("hrr_vector"))
            sim = hrr.similarity(target_vec, fact_vec)
            fact["score"] = (sim + 1.0) / 2.0 * fact["trust_score"]
            scored.append(fact)

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:limit]

    def _fts_candidates(
        self,
        query: str,
        category: str | None,
        min_trust: float,
        limit: int,
        namespace: str | None = None,
    ) -> list[dict]:
        """Get raw FTS5 candidates from the store.

        Uses the store's database connection directly for FTS5 MATCH
        with rank scoring. Normalizes FTS5 rank to [0, 1] range.
        """
        conn = self.store._conn

        # Sanitize query for FTS5: hyphens and special chars break MATCH.
        # Strategy: try original first; on failure, fall back to AND of
        # individual tokens; on further failure, fall back to OR.
        sanitized = self._sanitize_fts_query(query)

        # Build query - FTS5 rank is negative (lower = better match)
        # We need to join facts_fts with facts to get all columns
        params: list = []
        where_clauses = ["facts_fts MATCH ?"]
        params.append(sanitized)

        if category:
            where_clauses.append("f.category = ?")
            params.append(category)

        where_clauses.append("f.trust_score >= ?")
        params.append(min_trust)
        where_clauses.append(f"f.{_ACTIVE_CLAUSE}")
        if namespace is not None:
            where_clauses.append("f.namespace = ?")
            params.append(namespace)

        where_sql = " AND ".join(where_clauses)

        sql = f"""
            SELECT f.*, facts_fts.rank as fts_rank_raw
            FROM facts_fts
            JOIN facts f ON f.fact_id = facts_fts.rowid
            WHERE {where_sql}
            ORDER BY facts_fts.rank
            LIMIT ?
        """
        params.append(limit)

        rows = []
        # Non-blocking lock acquisition with a short timeout so that lock
        # contention from another thread cannot block prefetch beyond the
        # configured recall deadline (P0.5C). If the lock is contended, skip
        # the FTS5 query and return empty rather than blocking unboundedly.
        acquired = self.store._lock.acquire(timeout=0.010)
        if acquired:
            try:
                for attempt_query in (sanitized, self._sanitize_fts_query(query, mode="and"), self._sanitize_fts_query(query, mode="or")):
                    attempt_params = [attempt_query] + params[1:]
                    try:
                        rows = conn.execute(sql, attempt_params).fetchall()
                        if rows:
                            break
                    except Exception:
                        continue
            finally:
                self.store._lock.release()
        else:
            logger.debug("Store lock contended — skipping FTS5 candidate query")

        if not rows:
            return []

        # Normalize FTS5 rank: rank is negative, lower = better
        # Convert to positive score in [0, 1] range
        raw_ranks = [abs(row["fts_rank_raw"]) for row in rows]
        max_rank = max(raw_ranks) if raw_ranks else 1.0
        max_rank = max(max_rank, 1e-6)  # avoid div by zero

        results = []
        for row, raw_rank in zip(rows, raw_ranks, strict=False):
            fact = dict(row)
            fact.pop("fts_rank_raw", None)
            fact["fts_rank"] = raw_rank / max_rank  # normalize to [0, 1]
            results.append(fact)

        return results

    def _trigram_candidates(
        self,
        query: str,
        category: str | None,
        min_trust: float,
        limit: int,
        namespace: str | None = None,
    ) -> list[dict]:
        """Get trigram FTS5 candidates for partial-identifier lookup.

        Uses the contentless `facts_fts_tri` table (tokenize='trigram') to
        find facts containing the query as a substring — e.g. partial EVM
        addresses, transaction hashes, Solidity selectors, file-path
        fragments. Namespace and trust filters are applied in the WHERE
        clause so cross-namespace leakage is impossible.

        Trigram is candidate generation only: results are reranked by the
        existing Jaccard + trust + HRR pipeline in `search()`. No uncalibrated
        additive boost is applied.
        """
        conn = self.store._conn

        # Sanitize: split on whitespace, quote each token, escape internal
        # double-quotes. FTS5 trigram tokenizer handles substring matching.
        tokens = [t for t in query.split() if t]
        if not tokens:
            return []
        sanitized = " ".join('"' + t.replace('"', '""') + '"' for t in tokens)

        params: list = [sanitized]
        where_clauses = ["facts_fts_tri MATCH ?"]

        if category:
            where_clauses.append("f.category = ?")
            params.append(category)

        where_clauses.append("f.trust_score >= ?")
        params.append(min_trust)
        where_clauses.append(f"f.{_ACTIVE_CLAUSE}")
        if namespace is not None:
            where_clauses.append("f.namespace = ?")
            params.append(namespace)

        where_sql = " AND ".join(where_clauses)

        sql = f"""
            SELECT f.*, facts_fts_tri.rank as tri_rank_raw
            FROM facts_fts_tri
            JOIN facts f ON f.fact_id = facts_fts_tri.rowid
            WHERE {where_sql}
            ORDER BY facts_fts_tri.rank
            LIMIT ?
        """
        params.append(limit)

        rows = []
        with self.store._lock:
            try:
                rows = conn.execute(sql, params).fetchall()
            except Exception:
                # Trigram FTS5 may not be supported by this SQLite build;
                # degrade gracefully by returning no trigram candidates.
                return []

        if not rows:
            return []

        # Normalize trigram rank: rank is negative, lower = better
        raw_ranks = [abs(row["tri_rank_raw"]) for row in rows]
        max_rank = max(raw_ranks) if raw_ranks else 1.0
        max_rank = max(max_rank, 1e-6)

        results = []
        for row, raw_rank in zip(rows, raw_ranks, strict=False):
            fact = dict(row)
            fact.pop("tri_rank_raw", None)
            fact["fts_rank"] = raw_rank / max_rank  # normalize to [0, 1]
            results.append(fact)

        return results

    @staticmethod
    def _sanitize_fts_query(query: str, mode: str = "default") -> str:
        """Sanitize a query string for FTS5 MATCH.

        FTS5 treats hyphens as column-filter operators and several other
        characters as query syntax. This strips or escapes them to prevent
        "no such column" errors.

        Modes:
          - "default": quote each token individually (handles hyphens)
          - "and": space-separated tokens (implicit AND)
          - "or": OR-joined tokens (broader fallback)
        """
        # Remove FTS5 operators: AND, OR, NOT, *, ^, column:
        tokens = re.split(r"[\s\-\.]+", query.strip())
        tokens = [t.strip(".,;:!?\"'()[]{}#@<>") for t in tokens]
        tokens = [t for t in tokens if t]

        if not tokens:
            return query  # give up, let FTS5 handle it

        if mode == "or":
            return " OR ".join(f'"{t}"' for t in tokens)
        elif mode == "and":
            return " ".join(f'"{t}"' for t in tokens)
        else:
            # default: quote each token to handle hyphens
            return " ".join(f'"{t}"' for t in tokens)

    @staticmethod
    def _tokenize(text: str) -> set[str]:
        """Simple whitespace tokenization with lowercasing.

        Strips common punctuation. No stemming/lemmatization (Phase 1).
        """
        if not text:
            return set()
        # Split on whitespace, lowercase, strip punctuation
        tokens = set()
        for word in text.lower().split():
            cleaned = word.strip(".,;:!?\"'()[]{}#@<>")
            if cleaned:
                tokens.add(cleaned)
        return tokens

    @staticmethod
    def _jaccard_similarity(set_a: set, set_b: set) -> float:
        """Jaccard similarity coefficient: |A ∩ B| / |A ∪ B|."""
        if not set_a or not set_b:
            return 0.0
        intersection = len(set_a & set_b)
        union = len(set_a | set_b)
        return intersection / union if union > 0 else 0.0

    def _temporal_decay(self, timestamp_str: str | None) -> float:
        """Exponential decay: 0.5^(age_days / half_life_days).

        Returns 1.0 if decay is disabled or timestamp is missing.
        """
        if not self.half_life or not timestamp_str:
            return 1.0

        try:
            if isinstance(timestamp_str, str):
                # Parse ISO format timestamp from SQLite
                ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            else:
                ts = timestamp_str

            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)

            age_days = (datetime.now(timezone.utc) - ts).total_seconds() / 86400
            if age_days < 0:
                return 1.0

            return math.pow(0.5, age_days / self.half_life)
        except (ValueError, TypeError):
            return 1.0
