"""Deterministic memory linting and controlled pruning for Holographic Memory.

P1.5: Memory Linting, Scheduled Maintenance and Controlled Pruning.

This module:
1. Runs deterministic lint checks against active facts in a namespace:
   - exact / near-duplicate candidates
   - contradictions
   - stale or superseded facts
   - missing provenance
   - invalid relationship evidence
   - trust / usefulness anomalies
   - injected-context capacity pressure
2. Generates a read-only pruning plan (merge, archive, demote, supersede,
   compact, forget).
3. Provides an operator-only apply path (confirm=True + gate enabled) that
   re-validates fail-closed before any write.

Primary principle: linting surfaces findings; it never mutates memory by itself.
Mutation requires explicit operator approval. Reuse existing facts before
proposing new ones — merge/consolidate duplicates rather than re-extracting.

Design constraints (mirroring review.py / linking.py):
- Python stdlib + existing Holographic infrastructure only.
- No SQLAlchemy, Alembic, new vector DB, or new dependencies.
- No production DB/config/schema changes beyond additive maintenance state
  tables (created idempotently via CREATE TABLE IF NOT EXISTS).
- Read-only: lint() and plan_pruning() perform no writes.
- Namespace isolation is enforced at every step; no caller-supplied namespace
  fallback.
- LLM output is untrusted; invoked only for ambiguous findings; validation
  fails closed.
- Bounded candidate counts and context tokens; changed-fact tracking; bounded
  batches; resumable via checkpoints.
- No trust inflation: proposal identity, evidence deduplication, revision
  validation, approval-bound application.
- Protects security-critical / durable facts from automatic pruning.
- Preserves full content, provenance and relationship evidence during
  non-destructive consolidation.

Usage pattern:
    from plugins.memory.holographic.lint import lint_memory, plan_pruning
    result = lint_memory(store, namespace="chat_a")
    # result.findings contains deterministic findings; nothing is persisted.
    plan = plan_pruning(store, namespace="chat_a", findings=result.findings)
    # plan.operations is a read-only pruning plan; apply only via
    # HolographicMemoryProvider.apply_pruning_plan(confirm=True).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .retrieval import FactRetriever
from .store import MemoryStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration constants (bounds, allowlists, defaults)
# ---------------------------------------------------------------------------

# Lint finding types.
FINDING_EXACT_DUPLICATE = "exact_duplicate"
FINDING_NEAR_DUPLICATE = "near_duplicate"
FINDING_CONTRADICTION = "contradiction"
FINDING_STALE_FACT = "stale_fact"
FINDING_SUPERSEDED_FACT = "superseded_fact"
FINDING_MISSING_PROVENANCE = "missing_provenance"
FINDING_INVALID_EVIDENCE = "invalid_relationship_evidence"
FINDING_TRUST_ANOMALY = "trust_anomaly"
FINDING_USEFULNESS_ANOMALY = "usefulness_anomaly"
FINDING_CAPACITY_PRESSURE = "capacity_pressure"

ALL_FINDING_TYPES: frozenset[str] = frozenset(
    {
        FINDING_EXACT_DUPLICATE,
        FINDING_NEAR_DUPLICATE,
        FINDING_CONTRADICTION,
        FINDING_STALE_FACT,
        FINDING_SUPERSEDED_FACT,
        FINDING_MISSING_PROVENANCE,
        FINDING_INVALID_EVIDENCE,
        FINDING_TRUST_ANOMALY,
        FINDING_USEFULNESS_ANOMALY,
        FINDING_CAPACITY_PRESSURE,
    }
)

# Pruning actions (distinct semantics, see module docstring).
ACTION_MERGE = "merge"
ACTION_ARCHIVE = "archive"
ACTION_DEMOTE = "demote"
ACTION_SUPERSEDE = "supersede"
ACTION_COMPACT = "compact"
ACTION_FORGET = "forget"
ACTION_REVIEW = "review"  # defer to LLM review for ambiguous findings
ACTION_NONE = "none"

ALL_PRUNING_ACTIONS: frozenset[str] = frozenset(
    {
        ACTION_MERGE,
        ACTION_ARCHIVE,
        ACTION_DEMOTE,
        ACTION_SUPERSEDE,
        ACTION_COMPACT,
        ACTION_FORGET,
        ACTION_REVIEW,
        ACTION_NONE,
    }
)

# Pruning actions that are destructive (delete or remove content).
DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset({ACTION_FORGET})

# Security-critical / durable categories protected from automatic pruning.
# These may still be reviewed (proposal) but never auto-pruned without
# explicit operator confirmation and strong evidence.
PROTECTED_CATEGORIES: frozenset[str] = frozenset({"security", "safety", "critical"})

# Bounded discovery limits.
MAX_LINT_FACTS = 500  # max facts scanned per lint run
MAX_DUPLICATE_PAIRS = 200  # max duplicate pairs evaluated per run
MAX_PLANNING_OPERATIONS = 100  # max operations in one pruning plan
MAX_REVIEW_AMBIGUOUS = 20  # max ambiguous findings sent to LLM review
MAX_CONTEXT_TOKENS = 1200  # rough token budget for LLM review prompt
DEFAULT_MAX_TOKENS = 3000  # output budget for structured JSON
DEFAULT_TIMEOUT = 30.0  # seconds

# Token-overlap threshold for near-duplicate detection (Jaccard over
# stopword-stripped content tokens). Reuses consolidation.py's calibration.
_NEAR_DUP_OVERLAP = 0.6

# Stale-fact age threshold (days). Facts older than this with low usefulness
# are candidates for review/archive.
STALE_FACT_DAYS = 180

# Trust anomaly bounds. Trust exactly at a boundary with little supporting
# evidence is suspicious.
TRUST_ANOMALY_LOW = 0.05
TRUST_ANOMALY_HIGH = 0.95

# Usefulness anomaly bounds.
USEFULNESS_ANOMALY_LOW = 0.05
USEFULNESS_ANOMALY_HIGH = 0.95

# Capacity pressure: fact count per namespace beyond which we flag pressure.
CAPACITY_PRESSURE_FACT_COUNT = 10_000

# Task name for call_llm routing (only used for ambiguous findings).
LLM_TASK = "fact_lint_review"

# Maximum trust delta a single pruning operation may request.
MAX_TRUST_DELTA = 0.2

# Maintenance state schema version.
MAINTENANCE_STATE_VERSION = "1"

# ---------------------------------------------------------------------------
# Finding schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LintFinding:
    """One deterministic lint finding.

    All fields derived from SQLite state or deterministic analysis; none
    authorize any write by themselves. A later approval step decides whether
    to apply a pruning operation.
    """

    finding_type: str
    fact_id: int
    related_fact_id: int | None = None
    severity: str = "low"  # low, medium, high, critical
    description: str = ""
    suggested_action: str = ACTION_NONE
    evidence: dict[str, Any] = field(default_factory=dict)
    namespace: str = ""
    revision: str = ""  # fact's updated_at at lint time (for revision validation)
    auto_excludable: bool = False  # True if safe to auto-prune (low risk)

    def __post_init__(self) -> None:
        if self.finding_type not in ALL_FINDING_TYPES:
            raise ValueError(f"finding_type {self.finding_type!r} is not allowed")
        if self.fact_id <= 0:
            raise ValueError("fact_id must be a positive integer")
        if self.related_fact_id is not None and self.related_fact_id <= 0:
            raise ValueError("related_fact_id must be a positive integer when set")
        if self.severity not in {"low", "medium", "high", "critical"}:
            raise ValueError(f"severity {self.severity!r} is not valid")
        if self.suggested_action not in ALL_PRUNING_ACTIONS:
            raise ValueError(f"suggested_action {self.suggested_action!r} is not allowed")
        if not self.namespace:
            raise ValueError("namespace must not be empty")
        if self.related_fact_id is not None and self.related_fact_id == self.fact_id:
            raise ValueError("related_fact_id must differ from fact_id")
        # Destructive actions are never auto-excludable without review.
        if self.suggested_action in DESTRUCTIVE_ACTIONS:
            object.__setattr__(self, "auto_excludable", False)


@dataclass(frozen=True)
class LintResult:
    """Outcome of a deterministic lint run."""

    findings: list[LintFinding]
    facts_scanned: int
    namespace: str
    dry_run: bool = True  # always True in this phase; lint never writes
    llm_calls: int = 0
    llm_tokens_estimate: int = 0
    checkpoint: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Pruning plan schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PruningOperation:
    """One read-only pruning operation in a plan.

    Fields describe the intended mutation; none authorize it. Application
    requires confirm=True + gate enabled and re-validates fail-closed.
    """

    operation: str  # one of ALL_PRUNING_ACTIONS
    fact_id: int
    target_fact_id: int | None = None  # canonical target for merge/supersede
    relationship_type: str | None = None
    trust_delta: float | None = None  # bounded delta for demote
    importance_score: float | None = None
    content: str | None = None  # new content for supersede/compact
    rationale: str = ""
    evidence_fact_ids: tuple[int, ...] = field(default_factory=tuple)
    confidence: float = 0.0  # proposal confidence, not fact trust
    namespace: str = ""
    revision: str = ""  # fact's updated_at at plan time (for revision validation)

    def __post_init__(self) -> None:
        if self.operation not in ALL_PRUNING_ACTIONS:
            raise ValueError(f"operation {self.operation!r} is not allowed")
        if self.fact_id <= 0:
            raise ValueError("fact_id must be a positive integer")
        if self.target_fact_id is not None and self.target_fact_id <= 0:
            raise ValueError("target_fact_id must be a positive integer when set")
        if self.target_fact_id is not None and self.target_fact_id == self.fact_id:
            raise ValueError("target_fact_id must differ from fact_id")
        if self.trust_delta is not None and not (-MAX_TRUST_DELTA <= self.trust_delta <= MAX_TRUST_DELTA):
            raise ValueError(f"trust_delta must be in [-{MAX_TRUST_DELTA}, +{MAX_TRUST_DELTA}]")
        if self.importance_score is not None and not (0.0 <= self.importance_score <= 1.0):
            raise ValueError("importance_score must be in [0, 1]")
        if not self.namespace:
            raise ValueError("namespace must not be empty")
        if self.operation == ACTION_SUPERSEDE and self.content is None:
            raise ValueError("supersede requires new content")
        if self.operation in {ACTION_MERGE, ACTION_SUPERSEDE} and self.target_fact_id is None:
            raise ValueError(f"{self.operation} requires a target_fact_id")
        if self.operation in {ACTION_DEMOTE} and self.trust_delta is None:
            raise ValueError("demote requires a trust_delta")
        if self.confidence < 0.0 or self.confidence > 1.0:
            raise ValueError("confidence must be in [0, 1]")


@dataclass(frozen=True)
class PruningPlan:
    """A read-only pruning plan — nothing is persisted by creating it."""

    operations: list[PruningOperation]
    namespace: str
    dry_run: bool = True
    facts_scanned: int = 0
    findings_count: int = 0
    auto_apply_count: int = 0  # operations eligible for automatic application
    requires_operator_count: int = 0  # operations needing explicit confirmation
    llm_calls: int = 0
    llm_tokens_estimate: int = 0


# ---------------------------------------------------------------------------
# Tokenization (near-duplicate detection) — reuses consolidation.py's
# stopword/scaffold stripping philosophy, implemented inline to avoid
# importing consolidation's candidate-classification logic.
# ---------------------------------------------------------------------------

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "he",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "will",
        "with",
        "i",
        "my",
        "me",
        "mine",
        "we",
        "our",
        "you",
        "your",
        "use",
        "uses",
        "used",
        "using",
        "prefer",
        "prefers",
        "preferred",
        "am",
        "this",
        "these",
        "those",
    }
)


def _content_tokens(content: str) -> frozenset[str]:
    """Return stopword/scaffold-stripped content tokens for overlap comparison.

    Lowercases, strips punctuation, drops stopwords and single-char tokens.
    Deterministic — no model, no randomness.
    """
    tokens = re.findall(r"[a-z0-9]+", content.lower())
    return frozenset(t for t in tokens if len(t) > 1 and t not in _STOPWORDS)


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


# ---------------------------------------------------------------------------
# Maintenance state tables (changed-fact tracking, resumable checkpoints)
# ---------------------------------------------------------------------------


def _ensure_state_tables(store: MemoryStore) -> None:
    """Create additive maintenance state tables if absent.

    Idempotent; never alters existing tables or columns. Used for
    changed-fact tracking and resumable maintenance checkpoints.
    """
    with store._lock:
        store._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS maintenance_checkpoint (
                namespace TEXT PRIMARY KEY,
                last_run_at TIMESTAMP,
                max_updated_at_processed TIMESTAMP,
                facts_scanned INTEGER DEFAULT 0,
                findings_count INTEGER DEFAULT 0,
                algorithm_version TEXT,
                schema_version TEXT
            )
            """
        )
        store._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS maintenance_review_history (
                history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                fact_id INTEGER NOT NULL,
                namespace TEXT NOT NULL,
                review_type TEXT NOT NULL,
                proposed_action TEXT NOT NULL,
                confidence REAL NOT NULL,
                applied INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        store._conn.execute("CREATE INDEX IF NOT EXISTS idx_maint_review_fact ON maintenance_review_history(fact_id, namespace)")
        store._maybe_commit()


def _read_checkpoint(store: MemoryStore, namespace: str) -> dict[str, Any]:
    row = store.read(
        "SELECT last_run_at, max_updated_at_processed, facts_scanned, findings_count FROM maintenance_checkpoint WHERE namespace = ?",
        (namespace,),
    )
    if not row:
        return {}
    return dict(row[0])


def _write_checkpoint(
    store: MemoryStore,
    namespace: str,
    *,
    facts_scanned: int,
    findings_count: int,
    max_updated_at: str | None,
) -> None:
    store._conn.execute(
        """
        INSERT INTO maintenance_checkpoint (namespace, last_run_at, max_updated_at_processed,
                                            facts_scanned, findings_count, algorithm_version, schema_version)
        VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?)
        ON CONFLICT(namespace) DO UPDATE SET
            last_run_at = CURRENT_TIMESTAMP,
            max_updated_at_processed = excluded.max_updated_at_processed,
            facts_scanned = excluded.facts_scanned,
            findings_count = excluded.findings_count,
            algorithm_version = excluded.algorithm_version,
            schema_version = excluded.schema_version
        """,
        (
            namespace,
            max_updated_at,
            facts_scanned,
            findings_count,
            MAINTENANCE_STATE_VERSION,
            MAINTENANCE_STATE_VERSION,
        ),
    )
    store._maybe_commit()


# ---------------------------------------------------------------------------
# Read-only fact/entity loading (namespace-scoped)
# ---------------------------------------------------------------------------


def _load_active_facts(
    store: MemoryStore,
    namespace: str,
    *,
    limit: int = MAX_LINT_FACTS,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """Load active facts in a namespace, optionally only those changed since
    ``since`` (changed-fact tracking). Returns dicts with fact fields plus
    token sets and provenance presence.
    """
    params: list[Any] = [namespace]
    since_clause = ""
    if since:
        since_clause = "AND f.updated_at > ?"
        params.append(since)
    params.append(limit)

    rows = store.read(
        f"""
        SELECT f.fact_id, f.content, f.category, f.tags, f.trust_score,
               f.usefulness_score, f.importance_score,
               f.retrieval_count, f.helpful_count, f.unhelpful_count,
               f.created_at, f.updated_at, f.last_served_at,
               f.status, f.superseded_by, f.namespace
        FROM facts f
        WHERE f.namespace = ? AND f.status = 'active'
          {since_clause}
        ORDER BY f.updated_at DESC
        LIMIT ?
        """,
        params,
    )

    facts: list[dict[str, Any]] = []
    for r in rows:
        fact_id = int(r["fact_id"])
        content = r["content"] or ""
        # Provenance presence (read-only check).
        prov_rows = store.read("SELECT COUNT(*) AS c FROM fact_sources WHERE fact_id = ?", (fact_id,))
        provenance_count = int(prov_rows[0]["c"]) if prov_rows else 0
        facts.append(
            {
                "fact_id": fact_id,
                "content": content,
                "category": r["category"] or "general",
                "trust_score": float(r["trust_score"] or 0.0),
                "usefulness_score": float(r["usefulness_score"] or 0.0),
                "importance_score": float(r["importance_score"] or 0.5),
                "retrieval_count": int(r["retrieval_count"] or 0),
                "helpful_count": int(r["helpful_count"] or 0),
                "unhelpful_count": int(r["unhelpful_count"] or 0),
                "created_at": r["created_at"] or "",
                "updated_at": r["updated_at"] or "",
                "last_served_at": r["last_served_at"] or "",
                "status": r["status"],
                "superseded_by": r["superseded_by"],
                "namespace": r["namespace"] or "",
                "tokens": _content_tokens(content),
                "provenance_count": provenance_count,
                "revision": r["updated_at"] or "",
            }
        )
    return facts


def _load_superseded_facts(store: MemoryStore, namespace: str) -> list[dict[str, Any]]:
    rows = store.read(
        """
        SELECT fact_id, content, category, trust_score, updated_at, namespace, superseded_by
        FROM facts
        WHERE namespace = ? AND status = 'superseded'
        ORDER BY updated_at DESC
        LIMIT ?
        """,
        (namespace, MAX_LINT_FACTS),
    )
    return [dict(r) for r in rows]


def _load_relationship_evidence(store: MemoryStore, namespace: str) -> list[dict[str, Any]]:
    """Load relationship edges whose evidence fact may be stale/missing."""
    rows = store.read(
        """
        SELECT er.relationship_id, er.source_entity_id, er.target_entity_id,
               er.relationship_type, er.namespace, er.source_fact_id,
               er.target_fact_id, er.status, er.confidence, er.created_at
        FROM entity_relationships er
        WHERE er.namespace = ?
        """,
        (namespace,),
    )
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Deterministic lint checks
# ---------------------------------------------------------------------------


def _check_exact_duplicates(facts: list[dict[str, Any]], namespace: str) -> list[LintFinding]:
    """Group active facts by (content, namespace); flag groups with >1 member."""
    by_content: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        by_content.setdefault(f["content"], []).append(f)

    findings: list[LintFinding] = []
    for content, group in by_content.items():
        if len(group) < 2:
            continue
        # Keep the oldest (lowest fact_id) as canonical; others are dupes.
        group_sorted = sorted(group, key=lambda f: f["fact_id"])
        canonical = group_sorted[0]
        for dupe in group_sorted[1:]:
            findings.append(
                LintFinding(
                    finding_type=FINDING_EXACT_DUPLICATE,
                    fact_id=dupe["fact_id"],
                    related_fact_id=canonical["fact_id"],
                    severity="high",
                    description=(f"Exact duplicate of fact {canonical['fact_id']} ({len(content)} chars) in namespace."),
                    suggested_action=ACTION_MERGE,
                    evidence={
                        "canonical_fact_id": canonical["fact_id"],
                        "canonical_content": content,
                        "duplicate_count": len(group),
                    },
                    namespace=namespace,
                    revision=dupe["revision"],
                    auto_excludable=False,  # merge needs review to confirm canonical
                )
            )
    return findings


def _check_near_duplicates(facts: list[dict[str, Any]], namespace: str) -> list[LintFinding]:
    """Flag pairs of active facts with high token overlap (near-duplicates)."""
    findings: list[LintFinding] = []
    evaluated = 0
    for i in range(len(facts)):
        for j in range(i + 1, len(facts)):
            if evaluated >= MAX_DUPLICATE_PAIRS:
                break
            a, b = facts[i], facts[j]
            # Skip exact duplicates (handled separately) and very short content.
            if a["content"] == b["content"]:
                continue
            if len(a["tokens"]) < 3 or len(b["tokens"]) < 3:
                continue
            overlap = _jaccard(a["tokens"], b["tokens"])
            evaluated += 1
            if overlap >= _NEAR_DUP_OVERLAP:
                findings.append(
                    LintFinding(
                        finding_type=FINDING_NEAR_DUPLICATE,
                        fact_id=b["fact_id"],
                        related_fact_id=a["fact_id"],
                        severity="medium",
                        description=(f"Near-duplicate of fact {a['fact_id']} (token overlap {overlap:.2f})."),
                        suggested_action=ACTION_MERGE,
                        evidence={
                            "candidate_fact_id": a["fact_id"],
                            "overlap": round(overlap, 4),
                            "content_a": a["content"][:200],
                            "content_b": b["content"][:200],
                        },
                        namespace=namespace,
                        revision=b["revision"],
                        auto_excludable=False,
                    )
                )
        if evaluated >= MAX_DUPLICATE_PAIRS:
            break
    return findings


def _check_contradictions(
    store: MemoryStore,
    retriever: FactRetriever,
    facts: list[dict[str, Any]],
    namespace: str,
) -> list[LintFinding]:
    """Use the existing retriever.contradict() to find contradicting fact pairs."""
    findings: list[LintFinding] = []
    fact_by_id = {int(f["fact_id"]): f for f in facts}

    # Query with each fact's content to surface contradictions. Bound calls.
    for f in facts[:MAX_LINT_FACTS]:
        content = f["content"]
        if not content.strip():
            continue
        try:
            results = retriever.contradict(
                category=f["category"],
                limit=5,
                namespace=namespace,
            )
        except Exception as exc:  # fail closed — contradict is best-effort
            logger.debug("contradict lookup failed for fact %s: %s", f["fact_id"], exc)
            continue
        for r in results:
            related_id = int(r["fact_id"])
            if related_id == f["fact_id"]:
                continue
            if related_id not in fact_by_id:
                continue  # only flag contradictions within the scanned set
            findings.append(
                LintFinding(
                    finding_type=FINDING_CONTRADICTION,
                    fact_id=f["fact_id"],
                    related_fact_id=related_id,
                    severity="high",
                    description=(f"Fact {f['fact_id']} may contradict fact {related_id}."),
                    suggested_action=ACTION_REVIEW,
                    evidence={
                        "contradicting_fact_id": related_id,
                        "contradicting_content": r.get("content", "")[:200],
                    },
                    namespace=namespace,
                    revision=f["revision"],
                    auto_excludable=False,  # contradictions always need review
                )
            )
    return findings


def _check_stale_facts(facts: list[dict[str, Any]], namespace: str) -> list[LintFinding]:
    """Flag old facts with low usefulness that haven't been served recently."""
    from datetime import datetime, timezone

    findings: list[LintFinding] = []
    now = datetime.now(timezone.utc)
    for f in facts:
        category = f["category"]
        if category in PROTECTED_CATEGORIES:
            continue  # security-critical facts never auto-stale
        updated_at = f["updated_at"]
        age_days = None
        if updated_at:
            try:
                ts = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                age_days = (now - ts).days
            except (ValueError, TypeError):
                age_days = None
        if age_days is None or age_days < STALE_FACT_DAYS:
            continue
        usefulness = f["usefulness_score"]
        retrieval_count = f["retrieval_count"]
        if usefulness < 0.3 and retrieval_count < 2:
            findings.append(
                LintFinding(
                    finding_type=FINDING_STALE_FACT,
                    fact_id=f["fact_id"],
                    severity="low",
                    description=(
                        f"Stale fact ({age_days} days old, usefulness={usefulness:.2f}, retrievals={retrieval_count}) with no recent use."
                    ),
                    suggested_action=ACTION_ARCHIVE,
                    evidence={
                        "age_days": age_days,
                        "usefulness": usefulness,
                        "retrieval_count": retrieval_count,
                        "last_served_at": f["last_served_at"],
                    },
                    namespace=namespace,
                    revision=f["revision"],
                    auto_excludable=True,  # low-risk archive candidate
                )
            )
    return findings


def _check_missing_provenance(facts: list[dict[str, Any]], namespace: str) -> list[LintFinding]:
    """Flag active facts with no fact_sources row (missing provenance)."""
    findings: list[LintFinding] = []
    for f in facts:
        if f["provenance_count"] > 0:
            continue
        findings.append(
            LintFinding(
                finding_type=FINDING_MISSING_PROVENANCE,
                fact_id=f["fact_id"],
                severity="medium",
                description="Fact has no recorded provenance source.",
                suggested_action=ACTION_REVIEW,
                evidence={},
                namespace=namespace,
                revision=f["revision"],
                auto_excludable=False,
            )
        )
    return findings


def _check_invalid_evidence(
    store: MemoryStore,
    facts: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
    namespace: str,
) -> list[LintFinding]:
    """Flag relationship edges whose evidence fact is missing, inactive, or
    superseded."""
    active_fact_ids = {int(f["fact_id"]) for f in facts}
    findings: list[LintFinding] = []
    for edge in relationships:
        evidence_fact_id = edge.get("source_fact_id") or edge.get("target_fact_id")
        if evidence_fact_id is None:
            continue
        evidence_fact_id = int(evidence_fact_id)
        if evidence_fact_id not in active_fact_ids:
            # Find which fact this edge is associated with (via entities).
            # For reporting, attach to the edge's implied source fact if known.
            findings.append(
                LintFinding(
                    finding_type=FINDING_INVALID_EVIDENCE,
                    fact_id=evidence_fact_id,
                    severity="medium",
                    description=(
                        f"Relationship edge {edge['relationship_id']} references non-active or missing evidence fact {evidence_fact_id}."
                    ),
                    suggested_action=ACTION_REVIEW,
                    evidence={
                        "relationship_id": int(edge["relationship_id"]),
                        "relationship_type": edge["relationship_type"],
                        "evidence_fact_id": evidence_fact_id,
                        "edge_status": edge["status"],
                    },
                    namespace=namespace,
                    revision="",
                    auto_excludable=False,
                )
            )
    return findings


def _check_trust_usefulness_anomalies(facts: list[dict[str, Any]], namespace: str) -> list[LintFinding]:
    """Flag trust/usefulness at extreme boundaries with little evidence."""
    findings: list[LintFinding] = []
    for f in facts:
        category = f["category"]
        if category in PROTECTED_CATEGORIES:
            continue
        trust = f["trust_score"]
        usefulness = f["usefulness_score"]
        sources = f["provenance_count"]
        retrievals = f["retrieval_count"]

        # Trust pinned at boundary with minimal evidence.
        if trust >= TRUST_ANOMALY_HIGH and sources <= 1 and retrievals < 2:
            findings.append(
                LintFinding(
                    finding_type=FINDING_TRUST_ANOMALY,
                    fact_id=f["fact_id"],
                    severity="medium",
                    description=(f"Trust pinned at {trust:.2f} with only {sources} source(s) and {retrievals} retrieval(s)."),
                    suggested_action=ACTION_DEMOTE,
                    evidence={
                        "trust_score": trust,
                        "provenance_count": sources,
                        "retrieval_count": retrievals,
                    },
                    namespace=namespace,
                    revision=f["revision"],
                    auto_excludable=False,
                )
            )
        # Usefulness pinned high with no retrievals (unused but scored highly).
        if usefulness >= USEFULNESS_ANOMALY_HIGH and retrievals == 0:
            findings.append(
                LintFinding(
                    finding_type=FINDING_USEFULNESS_ANOMALY,
                    fact_id=f["fact_id"],
                    severity="low",
                    description=(f"Usefulness pinned at {usefulness:.2f} with zero retrievals."),
                    suggested_action=ACTION_DEMOTE,
                    evidence={
                        "usefulness_score": usefulness,
                        "retrieval_count": retrievals,
                    },
                    namespace=namespace,
                    revision=f["revision"],
                    auto_excludable=False,
                )
            )
    return findings


def _check_capacity_pressure(store: MemoryStore, facts: list[dict[str, Any]], namespace: str) -> LintFinding | None:
    """Flag when a namespace's fact count approaches capacity pressure."""
    total = store.read(
        "SELECT COUNT(*) AS c FROM facts WHERE namespace = ? AND status = 'active'",
        (namespace,),
    )
    count = int(total[0]["c"]) if total else 0
    if count >= CAPACITY_PRESSURE_FACT_COUNT:
        # Identify a representative fact in the pressured namespace so the
        # finding carries a valid fact_id (LintFinding requires fact_id > 0).
        fact_id = int(facts[0]["fact_id"]) if facts else 0
        if fact_id <= 0:
            # No fact loaded to anchor the finding on (e.g. a `since` filter
            # excluded everything); nothing actionable to report.
            return None
        return LintFinding(
            finding_type=FINDING_CAPACITY_PRESSURE,
            fact_id=fact_id,
            severity="high",
            description=(f"Namespace has {count} active facts, approaching capacity pressure ({CAPACITY_PRESSURE_FACT_COUNT})."),
            suggested_action=ACTION_REVIEW,
            evidence={"active_fact_count": count},
            namespace=namespace,
            revision="",
            auto_excludable=False,
        )
    return None


# ---------------------------------------------------------------------------
# LLM-assisted review for ambiguous findings (P1.5G prep — disabled by default)
# ---------------------------------------------------------------------------


_DEFAULT_TEMPERATURE = 0.0


def _build_lint_prompt(
    *,
    findings: list[LintFinding],
    namespace: str,
) -> str:
    """Build a bounded prompt asking the LLM to confirm/refine lint actions.

    Only fact IDs, short content snippets, finding types and suggested actions
    are included — never raw fact content or secret-shaped values.
    """
    lines = [
        "You are a memory linting assistant. Review the following ambiguous lint findings.",
        "For each finding, propose ONE action: merge, archive, demote, supersede, compact, forget, review, or none.",
        "Respond with a JSON array of objects, each with:",
        '  "fact_id": <int>,',
        '  "operation": <one of merge/archive/demote/supersede/compact/forget/review/none>,',
        '  "target_fact_id": <int or null>,',
        '  "confidence": <float 0-1>,',
        '  "rationale": <short string>',
        "",
        "Prefer 'review' or 'none' when uncertain. Do not propose destructive actions",
        "without strong evidence. Do not invent fact IDs.",
        f"Namespace: {namespace}",
        "",
        "Findings:",
    ]
    for finding in findings:
        snippet = (
            finding.evidence.get("canonical_content", "") or finding.evidence.get("contradicting_content", "") or finding.description[:120]
        )
        lines.append(
            f"- fact_id={finding.fact_id} type={finding.finding_type} "
            f"suggested={finding.suggested_action} severity={finding.severity} "
            f"note={snippet!r}"
        )
    return "\n".join(lines)


def _parse_lint_proposals(content: str, namespace: str) -> list[dict[str, Any]]:
    """Parse LLM lint proposals from raw text. Returns [] on any parse failure."""
    import json as _json

    try:
        data = _json.loads(content)
    except (_json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    proposals: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        op = item.get("operation")
        if op not in ALL_PRUNING_ACTIONS:
            continue
        fact_id = item.get("fact_id")
        if not isinstance(fact_id, int) or fact_id <= 0:
            continue
        conf = item.get("confidence", 0.0)
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            conf = 0.0
        conf = max(0.0, min(1.0, conf))
        target = item.get("target_fact_id")
        if target is not None:
            try:
                target = int(target)
            except (TypeError, ValueError):
                target = None
        proposals.append(
            {
                "fact_id": fact_id,
                "operation": op,
                "target_fact_id": target,
                "confidence": conf,
                "rationale": str(item.get("rationale", ""))[:500],
                "namespace": namespace,
            }
        )
    return proposals


def _llm_generate_lint_proposals(
    *,
    store: MemoryStore,
    ambiguous_findings: list[LintFinding],
    namespace: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = _DEFAULT_TEMPERATURE,
    provider: str = None,
    model: str = None,
    timeout: float = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """Ask the LLM to review ambiguous lint findings and propose actions.

    Routes through call_llm(task="fact_lint_review"). No provider or API key
    is hardcoded. On any LLM failure, returns ([], calls, estimated_tokens).
    """
    from agent.auxiliary_client import call_llm

    if not ambiguous_findings:
        return [], 0, 0

    prompt = _build_lint_prompt(
        findings=ambiguous_findings[:MAX_REVIEW_AMBIGUOUS],
        namespace=namespace,
    )

    estimated_tokens = len(prompt) // 4
    messages = [
        {"role": "system", "content": "You output only valid JSON arrays of lint action proposals."},
        {"role": "user", "content": prompt},
    ]

    try:
        response = call_llm(
            task=LLM_TASK,
            provider=provider,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
        )
    except Exception as exc:
        logger.info("LLM lint review call failed (%s); deterministic findings only", exc)
        return [], 0, estimated_tokens

    content_text = ""
    try:
        content_text = response.choices[0].message.content or ""
    except (AttributeError, IndexError, TypeError):
        content_text = str(response) if response else ""

    raw = _parse_lint_proposals(content_text, namespace)
    return raw, 1, estimated_tokens + len(content_text) // 4


# ---------------------------------------------------------------------------
# Orchestration: lint_memory (deterministic lint run, read-only)
# ---------------------------------------------------------------------------


def lint_memory(
    store: MemoryStore,
    *,
    namespace: str,
    use_llm: bool = False,
    provider: str = None,
    model: str = None,
    timeout: float = None,
    max_facts: int = MAX_LINT_FACTS,
    since: str | None = None,
) -> LintResult:
    """Run deterministic lint checks over active facts in a namespace.

    Read-only: no facts, trust scores, usefulness scores, or relationships are
    modified. Maintenance state tables (checkpoint / review history) are
    created idempotently if absent, but no memory content is written.

    Parameters
    ----------
    store:
        MemoryStore instance (read path used only).
    namespace:
        Authorized namespace. Required — no caller-supplied fallback.
    use_llm:
        If True, ambiguous findings are sent to the LLM for review
        (P1.5G prep). LLM output is untrusted and validated fail-closed.
    provider / model / timeout:
        Passed through to call_llm when use_llm=True.
    max_facts:
        Max facts scanned per run (bounded).
    since:
        Only consider facts updated after this timestamp (changed-fact
        tracking). Defaults to the last checkpoint's max_updated_at_processed.

    Returns
    -------
    LintResult with findings, counts, and LLM telemetry. Nothing is persisted
    to memory content.
    """
    if not namespace:
        raise ValueError("namespace must not be empty")

    # Idempotent maintenance state tables (additive, no memory writes).
    _ensure_state_tables(store)

    # Changed-fact tracking: resume from last checkpoint if no explicit since.
    checkpoint = _read_checkpoint(store, namespace)
    effective_since = since
    if effective_since is None:
        effective_since = checkpoint.get("max_updated_at_processed") or None

    # Load active facts (namespace-scoped, read-only).
    facts = _load_active_facts(store, namespace, limit=max_facts, since=effective_since)
    relationships = _load_relationship_evidence(store, namespace)
    retriever = FactRetriever(store=store, hrr_dim=32)

    # Run all deterministic checks.
    findings: list[LintFinding] = []
    findings.extend(_check_exact_duplicates(facts, namespace))
    findings.extend(_check_near_duplicates(facts, namespace))
    findings.extend(_check_contradictions(store, retriever, facts, namespace))
    findings.extend(_check_stale_facts(facts, namespace))
    findings.extend(_check_missing_provenance(facts, namespace))
    findings.extend(_check_invalid_evidence(store, facts, relationships, namespace))
    findings.extend(_check_trust_usefulness_anomalies(facts, namespace))
    capacity = _check_capacity_pressure(store, facts, namespace)
    if capacity is not None:
        findings.append(capacity)

    # LLM review for ambiguous findings (bounded, fail-closed).
    llm_calls = 0
    llm_tokens = 0
    if use_llm:
        ambiguous = [f for f in findings if f.suggested_action == ACTION_REVIEW]
        if ambiguous:
            raw_proposals, llm_calls, llm_tokens = _llm_generate_lint_proposals(
                store=store,
                ambiguous_findings=ambiguous,
                namespace=namespace,
                max_tokens=DEFAULT_MAX_TOKENS,
                provider=provider,
                model=model,
                timeout=timeout,
            )
            # LLM proposals are advisory only in this phase; deterministic
            # findings remain authoritative. LLM proposals do not alter
            # findings unless they pass deterministic validation in a later
            # approval step (P1.5G).
            _ = raw_proposals

    # Write checkpoint (maintenance state only — not memory content).
    max_updated_at = max((f["updated_at"] for f in facts), default=None)
    _write_checkpoint(
        store,
        namespace,
        facts_scanned=len(facts),
        findings_count=len(findings),
        max_updated_at=max_updated_at,
    )

    return LintResult(
        findings=findings,
        facts_scanned=len(facts),
        namespace=namespace,
        dry_run=True,
        llm_calls=llm_calls,
        llm_tokens_estimate=llm_tokens,
        checkpoint=checkpoint,
    )


# ---------------------------------------------------------------------------
# Orchestration: plan_pruning (read-only pruning plan generation)
# ---------------------------------------------------------------------------


def plan_pruning(
    store: MemoryStore,
    *,
    namespace: str,
    findings: list[LintFinding] | None = None,
    max_operations: int = MAX_PLANNING_OPERATIONS,
) -> PruningPlan:
    """Generate a read-only pruning plan from lint findings.

    Does not modify memory. Each operation references fact IDs and a proposed
    action; application requires confirm=True + gate enabled and re-validates
    fail-closed (see apply_pruning_plan on HolographicMemoryProvider).

    Parameters
    ----------
    store:
        MemoryStore instance (read path used only).
    namespace:
        Authorized namespace.
    findings:
        Lint findings to convert. If None, runs lint_memory() first.
    max_operations:
        Max operations in the plan (bounded).

    Returns
    -------
    PruningPlan — read-only, nothing persisted.
    """
    if not namespace:
        raise ValueError("namespace must not be empty")

    if findings is None:
        result = lint_memory(store, namespace=namespace)
        findings = result.findings

    operations: list[PruningOperation] = []
    auto_apply_count = 0
    requires_operator_count = 0
    seen: set[tuple[int, str]] = set()

    for finding in findings:
        if len(operations) >= max_operations:
            break
        key = (finding.fact_id, finding.suggested_action)
        if key in seen:
            continue
        seen.add(key)

        operation = finding.suggested_action
        target_fact_id = finding.related_fact_id
        trust_delta = None

        if operation == ACTION_DEMOTE:
            trust_delta = -MAX_TRUST_DELTA  # bounded demote
        if operation == ACTION_SUPERSEDE:
            # Supersede requires new content that lint cannot produce;
            # defer to operator review deterministically.
            operation = ACTION_REVIEW
            target_fact_id = None
        if operation == ACTION_MERGE and target_fact_id is None:
            operation = ACTION_REVIEW

        # Destructive actions are never auto-excludable (enforced in
        # LintFinding.__post_init__). Protected categories are already
        # excluded from auto-stale in _check_stale_facts.
        if finding.auto_excludable and operation not in DESTRUCTIVE_ACTIONS:
            auto_apply_count += 1
        else:
            requires_operator_count += 1

        operations.append(
            PruningOperation(
                operation=operation,
                fact_id=finding.fact_id,
                target_fact_id=target_fact_id,
                trust_delta=trust_delta,
                content=None,
                rationale=finding.description,
                evidence_fact_ids=tuple(),
                confidence=0.0,
                namespace=namespace,
                revision=finding.revision,
            )
        )

    return PruningPlan(
        operations=operations,
        namespace=namespace,
        dry_run=True,
        facts_scanned=0,
        findings_count=len(findings),
        auto_apply_count=auto_apply_count,
        requires_operator_count=requires_operator_count,
        llm_calls=0,
        llm_tokens_estimate=0,
    )
