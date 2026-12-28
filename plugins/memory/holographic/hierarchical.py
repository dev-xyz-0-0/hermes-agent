"""P2.3 — L0/L1/L2 hierarchical retrieval over topic indexes.

Progressive context retrieval:

  L0 — topic abstracts / Maps of Content: what topics exist in a namespace,
       their hierarchy, fact counts, dirty status. Read-only discovery.
  L1 — deterministic compiled topic overviews: the facts assigned to each
       relevant topic, with per-topic summaries, bounded by token budget.
  L2 — full authoritative facts + supporting evidence: full content + entity
       links for the most relevant fact IDs.

Design constraints (from P2.1 / P2.2):
- Deterministic: same facts + same topics + same query → same result.
- Namespace-isolated: every operation carries an explicit namespace.
- Fail-closed: invalid namespace/scope → error; MaintenanceScope rejected.
- Read-only: no fact/topic mutations occur during retrieval.
- No LLM involvement: pure keyword/token-based scoring.
- Disabled by default behind `memory_hierarchical_retrieval_enabled`.

All database access goes through the existing `MemoryStore` topic APIs
(`topic_browse`, `topic_get`, `get_fact`, `topic_facts_for_fact`, `topic_search`)
plus the legacy `FactRetriever.search` fallback (FTS5/HRR).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Optional

from agent.model_metadata import estimate_tokens_rough

from .scope import MaintenanceScope, RetrievalScope
from .store import MemoryStore, _resolve_store_namespace
from .topic_index import Topic, _keywords


class Tier:
    """Retrieval tier constants."""

    L0 = "L0"
    L1 = "L1"
    L2 = "L2"


# Header prepended to every hierarchical result block (accounted in token budget).
HIERARCHICAL_HEADER = "# Holographic Memory (topic hierarchy)"


@dataclass(frozen=True)
class TopicTierEntry:
    """L0 entry: one discovered topic with relevance to the query."""

    topic_id: str
    topic_type: str
    name: str
    path: str
    parent_topic_id: Optional[str]
    fact_count: int
    dirty: bool
    compiled_at: Optional[str]
    relevance: float  # 0.0-1.0 query-term coverage of the topic


@dataclass(frozen=True)
class TopicOverview:
    """L1 entry: one topic's compiled facts overview."""

    topic_id: str
    topic_type: str
    name: str
    path: str
    parent_topic_id: Optional[str]
    fact_ids: tuple[int, ...]
    fact_count: int
    compiled_at: Optional[str]
    dirty: bool
    relevance: float


@dataclass(frozen=True)
class FactEntry:
    """L2 entry: one full authoritative fact with supporting evidence."""

    fact_id: int
    content: str
    category: str
    tags: str
    trust_score: float
    usefulness_score: float
    importance_score: float
    entities: tuple[dict, ...]
    topic_ids: tuple[str, ...]  # topics this fact is assigned to
    relevance: float  # max relevance across its topics


@dataclass(frozen=True)
class HierarchicalResult:
    """Complete L0/L1/L2 retrieval result."""

    query: str
    namespace: str
    l0_topics: tuple[TopicTierEntry, ...]
    l1_overviews: tuple[TopicOverview, ...]
    l2_facts: tuple[FactEntry, ...]
    total_facts: int  # distinct fact IDs across L1/L2
    estimated_tokens: int
    token_budget: int
    budget_exceeded: bool
    topics_searched: int
    elapsed_ms: float
    fallback_used: bool  # True when legacy FTS5/HRR was used instead of topics


def _topic_relevance(topic: Topic, query_tokens: frozenset[str]) -> float:
    """Query-term coverage of a topic: fraction of query tokens appearing in
    the topic's name/path/keywords/entity_keywords. Deterministic, in [0,1]."""
    if not query_tokens:
        return 0.0
    text = " ".join(
        [
            topic.name or "",
            topic.path or "",
            ",".join(topic.keywords),
            ",".join(topic.entity_keywords),
        ]
    )
    topic_tokens = frozenset(_keywords(text))
    if not topic_tokens:
        return 0.0
    matched = query_tokens & topic_tokens
    return len(matched) / len(query_tokens)


def _format_fact_line(fact: FactEntry) -> str:
    """Render one L2 fact as a single compact line (never truncated)."""
    entities = ""
    if fact.entities:
        names = ", ".join(e.get("name", "") for e in fact.entities if e.get("name"))
        if names:
            entities = f" [{names}]"
    return f"- #{fact.fact_id} [{fact.category}] {fact.content}{entities}"


class HierarchicalRetriever:
    """Progressive L0/L1/L2 retrieval over compiled topic indexes.

    ``store`` is required. ``retriever`` (a :class:`FactRetriever`) is optional
    and only used as the legacy FTS5/HRR fallback when the topic index has no
    matching facts for a query.
    """

    def __init__(
        self,
        store: MemoryStore,
        retriever: Optional[object] = None,
        compiled_snapshots_enabled: bool = False,
    ) -> None:
        self.store = store
        self.retriever = retriever
        self.compiled_snapshots_enabled = bool(compiled_snapshots_enabled)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        *,
        namespace: str | None = None,
        scope: RetrievalScope | None = None,
        token_budget: int = 700,
        max_topics: int = 8,
        max_facts_per_topic: int = 6,
        min_topic_relevance: float = 0.0,
        use_fallback: bool = True,
    ) -> HierarchicalResult:
        """Run progressive L0/L1/L2 retrieval for ``query``.

        Pipeline:
          1. Resolve namespace (fail-closed).
          2. L0: discover relevant topics via `topic_search` + `topic_browse`.
          3. L1: compile per-topic fact overviews (`topic_get` with facts).
          4. L2: fetch full authoritative facts (`get_fact`), deduped across
             topics, bounded by token budget.
          5. Fallback to legacy `FactRetriever.search` when no topic facts
             match and `use_fallback` is true.

        Never truncates fact content; oversized facts are omitted entirely so
        the rendered block never exceeds ``token_budget``.
        """
        started = time.monotonic()
        resolved_namespace = _resolve_store_namespace(namespace, scope, "hierarchical_retrieve")
        if isinstance(scope, MaintenanceScope):
            raise ValueError(
                "MaintenanceScope cannot be used for ordinary hierarchical retrieval. "
                "Use a RetrievalScope resolved from trusted runtime identity."
            )

        token_budget = max(50, int(token_budget))
        max_topics = max(1, int(max_topics))
        max_facts_per_topic = max(1, int(max_facts_per_topic))

        query_tokens = frozenset(_keywords(query or ""))
        fallback_used = False

        # ---- L0: topic discovery -------------------------------------
        # Keyword search over topic name/path/keywords/entity_keywords.
        discovered = self.store.topic_search(
            query=query or "",
            namespace=resolved_namespace,
            limit=max_topics * 3,
        )
        # Also load the full Map of Content for hierarchy context (dirty flags,
        # compiled_at, parent/child relationships). Read-only; no mutation.
        try:
            moc = self.store.topic_browse(namespace=resolved_namespace)
        except Exception:
            moc = None  # topic_browse never raises on valid input; be defensive

        topic_map = {t.topic_id: t for t in (moc.topics if moc else [])}

        l0_entries: list[TopicTierEntry] = []
        seen_topic_ids: set[str] = set()
        for t in discovered:
            if t.topic_id in seen_topic_ids:
                continue
            seen_topic_ids.add(t.topic_id)
            relevance = _topic_relevance(t, query_tokens)
            if relevance < min_topic_relevance:
                continue
            full_topic = topic_map.get(t.topic_id, t)
            l0_entries.append(
                TopicTierEntry(
                    topic_id=full_topic.topic_id,
                    topic_type=full_topic.topic_type,
                    name=full_topic.name,
                    path=full_topic.path,
                    parent_topic_id=full_topic.parent_topic_id,
                    fact_count=len(full_topic.fact_ids) if full_topic.fact_ids else 0,
                    dirty=bool(full_topic.dirty),
                    compiled_at=full_topic.compiled_at,
                    relevance=relevance,
                )
            )

        # Sort by relevance desc, then topic_id for determinism; cap topics.
        l0_entries.sort(key=lambda e: (-e.relevance, e.topic_id))
        l0_entries = l0_entries[:max_topics]

        # ---- L1: per-topic compiled fact overviews -------------------
        l1_overviews: list[TopicOverview] = []
        ordered_fact_ids: list[int] = []
        fact_topic_relevance: dict[int, float] = {}
        fact_to_topic_ids: dict[int, set[str]] = {}

        for entry in l0_entries:
            snapshot = None
            if self.compiled_snapshots_enabled:
                # P2.4: serve a persistent snapshot only when it is valid and
                # its fact_content_revision still matches the supporting facts.
                # Otherwise fall back to live compilation (P2.3 behavior).
                snapshot = self.store.get_valid_compiled_snapshot(
                    entry.topic_id, resolved_namespace, "L1"
                )
            if snapshot is not None:
                try:
                    supporting = json.loads(snapshot["supporting_fact_ids"] or "[]")
                except (ValueError, TypeError):
                    supporting = []
                content = json.loads(snapshot["content"] or "{}")
                fact_ids = tuple(int(x) for x in supporting)
                l1_overviews.append(
                    TopicOverview(
                        topic_id=entry.topic_id,
                        topic_type=content.get("topic_type", entry.topic_type),
                        name=content.get("name", entry.name),
                        path=content.get("path", entry.path),
                        parent_topic_id=content.get("parent_topic_id")
                        or entry.parent_topic_id,
                        fact_ids=fact_ids,
                        fact_count=len(fact_ids),
                        compiled_at=content.get("compiled_at", entry.compiled_at),
                        dirty=False,
                        relevance=entry.relevance,
                    )
                )
                serving_ids = fact_ids
            else:
                topic = self.store.topic_get(
                    topic_id=entry.topic_id,
                    namespace=resolved_namespace,
                    include_facts=True,
                )
                if topic is None:
                    continue
                l1_overviews.append(
                    TopicOverview(
                        topic_id=topic.topic_id,
                        topic_type=topic.topic_type,
                        name=topic.name,
                        path=topic.path,
                        parent_topic_id=topic.parent_topic_id,
                        fact_ids=topic.fact_ids,
                        fact_count=len(topic.fact_ids),
                        compiled_at=topic.compiled_at,
                        dirty=bool(topic.dirty),
                        relevance=entry.relevance,
                    )
                )
                serving_ids = topic.fact_ids
            for fid in serving_ids:
                ordered_fact_ids.append(fid)
                fact_topic_relevance[fid] = max(fact_topic_relevance.get(fid, 0.0), entry.relevance)
                fact_to_topic_ids.setdefault(fid, set()).add(entry.topic_id)

        # Deduplicate fact IDs preserving first-seen order (highest-relevance
        # topic wins the ordering slot).
        deduped_fact_ids: list[int] = []
        seen_fact_ids: set[int] = set()
        for fid in ordered_fact_ids:
            if fid not in seen_fact_ids:
                seen_fact_ids.add(fid)
                deduped_fact_ids.append(fid)

        # ---- L2: full authoritative facts, token-budgeted ------------
        max_l2 = max_facts_per_topic * max_topics
        candidate_fact_ids = deduped_fact_ids[:max_l2]

        l2_facts: list[FactEntry] = []
        used_tokens = 0
        budget_exceeded = False
        header_tokens = estimate_tokens_rough(HIERARCHICAL_HEADER)
        remaining = token_budget - header_tokens

        for fid in candidate_fact_ids:
            fact = self.store.get_fact(fid, namespace=resolved_namespace)
            if fact is None:
                continue
            topic_rows = self.store.topic_facts_for_fact(fact_id=fid, namespace=resolved_namespace)
            topic_ids = tuple(t.topic_id for t in topic_rows)

            entry = FactEntry(
                fact_id=int(fact["fact_id"]),
                content=fact.get("content", ""),
                category=fact.get("category", "general"),
                tags=fact.get("tags", ""),
                trust_score=float(fact.get("trust_score", 0.0) or 0.0),
                usefulness_score=float(fact.get("usefulness_score", 0.5) or 0.5),
                importance_score=float(fact.get("importance_score", 0.5) or 0.5),
                entities=tuple({"name": e.get("name", ""), "type": e.get("type", "")} for e in fact.get("entities", [])),
                topic_ids=topic_ids,
                relevance=fact_topic_relevance.get(int(fact["fact_id"]), 0.0),
            )

            line = _format_fact_line(entry)
            cost = estimate_tokens_rough(line)
            # Oversized facts are omitted entirely — never truncated, never
            # forced in — so technical values/addresses/paths stay intact.
            if cost > remaining:
                budget_exceeded = True
                continue
            l2_facts.append(entry)
            used_tokens += cost
            remaining -= cost
            if remaining <= 0:
                budget_exceeded = True
                break

        # ---- Fallback: legacy FTS5/HRR search when no topic facts -----
        if not l2_facts and use_fallback and self.retriever is not None:
            try:
                legacy = self.retriever.search(
                    query or "",
                    min_trust=0.0,
                    limit=max_facts_per_topic,
                    namespace=resolved_namespace,
                    scope=scope,
                )
                fallback_used = True
                remaining = token_budget - header_tokens
                for fact in legacy:
                    entry = FactEntry(
                        fact_id=int(fact["fact_id"]),
                        content=fact.get("content", ""),
                        category=fact.get("category", "general"),
                        tags=fact.get("tags", ""),
                        trust_score=float(fact.get("trust_score", 0.0) or 0.0),
                        usefulness_score=float(fact.get("usefulness_score", 0.5) or 0.5),
                        importance_score=float(fact.get("importance_score", 0.5) or 0.5),
                        entities=tuple({"name": e.get("name", ""), "type": e.get("type", "")} for e in fact.get("entities", [])),
                        topic_ids=(),
                        relevance=float(fact.get("score", 0.0) or 0.0),
                    )
                    line = _format_fact_line(entry)
                    cost = estimate_tokens_rough(line)
                    if cost > remaining:
                        budget_exceeded = True
                        continue
                    l2_facts.append(entry)
                    used_tokens += cost
                    remaining -= cost
                    if remaining <= 0:
                        budget_exceeded = True
                        break
            except Exception:
                # Fallback must never break hierarchical retrieval.
                fallback_used = False

        estimated_tokens = header_tokens + used_tokens
        elapsed_ms = (time.monotonic() - started) * 1000

        return HierarchicalResult(
            query=query or "",
            namespace=resolved_namespace,
            l0_topics=tuple(l0_entries),
            l1_overviews=tuple(l1_overviews),
            l2_facts=tuple(l2_facts),
            total_facts=len(deduped_fact_ids),
            estimated_tokens=estimated_tokens,
            token_budget=token_budget,
            budget_exceeded=budget_exceeded,
            topics_searched=len(l0_entries),
            elapsed_ms=elapsed_ms,
            fallback_used=fallback_used,
        )


__all__ = [
    "Tier",
    "HIERARCHICAL_HEADER",
    "TopicTierEntry",
    "TopicOverview",
    "FactEntry",
    "HierarchicalResult",
    "_topic_relevance",
    "_format_fact_line",
    "HierarchicalRetriever",
]
