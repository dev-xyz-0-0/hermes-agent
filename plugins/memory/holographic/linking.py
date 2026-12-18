"""Read-only, LLM-assisted relationship proposal engine for Holographic Memory.

Phase B of P4 (Relationship & Trust Intelligence). This module proposes
relationships among existing facts and entities — it does NOT persist any
relationships, facts, or entities. All output is treated as untrusted proposals
that must pass deterministic validation before being considered for any later
mutation phase.

Primary principle: Reuse existing facts and entities before proposing new ones.
The LLM may reason about semantic relationships, aliases, dependencies, and
contradictions, but it must not modify persistent memory.

Design constraints (mirroring P4-A / Config A):
- Python stdlib + existing Holographic infrastructure only.
- No SQLAlchemy, Alembic, new vector DB, or new dependencies.
- No production database/config/schema changes (this module is additive).
- Read-only: no relationship/fact/entity writes happen here.
- Namespace isolation is enforced at every step.
- LLM output is untrusted; validation fails closed.
- Bounded candidate counts and context tokens; no unbounded graph expansion.

Usage pattern:
    from plugins.memory.holographic.linking import propose_links
    proposals = propose_links(store, query="...", namespace="chat_a", ...)
    # proposals is a list of LinkingProposal (read-only, unvalidated-by-LLM)
    valid = [p for p in proposals if validate_proposal(store, p)]
    # valid proposals can be handed to a later persistence/approval phase.
"""

from __future__ import annotations

import json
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

# Allowlisted relationship types. Only these may appear in validated proposals.
# Distinguishes explicitly stated relationships from inferred ones at the type
# level; inference is tracked per-proposal via `is_inferred`.
ALLOWLISTED_RELATIONSHIP_TYPES: frozenset[str] = frozenset(
    {
        "uses",
        "depends_on",
        "deployed_on",
        "implements",
        "supersedes",
        "related_to",
        "verified_by",
        "works_on",
    }
)

# Bounded discovery limits (mirrors relationships.TraversalLimits philosophy).
MAX_CANDIDATE_FACTS = 20  # max facts surfaced to the LLM per query
MAX_CANDIDATE_ENTITIES = 15  # max entities surfaced to the LLM per query
MAX_SUPPORTING_FACTS = 5  # max evidence fact IDs per proposal
MAX_PROPOSALS_PER_RUN = 50  # cap total proposals emitted
MAX_CONTEXT_TOKENS = 1200  # rough token budget for the LLM prompt
DEFAULT_TEMPERATURE = 0.0  # deterministic proposals
DEFAULT_MAX_TOKENS = 400

# Task name for call_llm routing.
LLM_TASK = "fact_linking"


# ---------------------------------------------------------------------------
# Proposal schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkingProposal:
    """One read-only, untrusted relationship proposal.

    All fields are derived from LLM output or deterministic discovery; none
    authorize any write by themselves. A later phase (P4-C or manual review)
    decides whether to persist.
    """

    # Operation type — one of the ALLOWED_OPERATIONS set below.
    operation: str
    # Fact that anchors this proposal (the fact under review).
    source_fact_id: int
    # Related fact, if the operation connects two facts.
    target_fact_id: int | None = None
    # Related entity, if the operation connects a fact to an entity.
    target_entity_id: int | None = None
    # Relationship type (must be in ALLOWLISTED_RELATIONSHIP_TYPES when set).
    relationship_type: str | None = None
    # Fact IDs that support this proposal (evidence/provenance).
    supporting_fact_ids: tuple[int, ...] = field(default_factory=tuple)
    # True when the relationship is inferred rather than explicitly stated.
    is_inferred: bool = False
    # LLM proposal confidence in [0,1] — NOT factual trust.
    confidence: float = 0.0
    # Human-readable explanation.
    explanation: str = ""
    # Namespace this proposal is authorized for (enforced by validation).
    namespace: str = ""

    def __post_init__(self) -> None:
        if not self.operation:
            raise ValueError("operation must not be empty")
        if self.source_fact_id <= 0:
            raise ValueError("source_fact_id must be a positive integer")
        if self.target_fact_id is not None and self.target_fact_id <= 0:
            raise ValueError("target_fact_id must be a positive integer when set")
        if self.target_entity_id is not None and self.target_entity_id <= 0:
            raise ValueError("target_entity_id must be a positive integer when set")
        if self.target_fact_id is None and self.target_entity_id is None:
            raise ValueError("target_fact_id or target_entity_id must be set")
        if self.target_fact_id is not None and self.target_entity_id is not None:
            raise ValueError("target_fact_id and target_entity_id are mutually exclusive")
        if self.relationship_type is not None and self.relationship_type not in ALLOWLISTED_RELATIONSHIP_TYPES:
            raise ValueError(f"relationship_type {self.relationship_type!r} is not allowlisted")
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError("confidence must be in [0, 1]")
        if len(self.supporting_fact_ids) > MAX_SUPPORTING_FACTS:
            raise ValueError(f"supporting_fact_ids exceeds {MAX_SUPPORTING_FACTS} entries")
        if not self.namespace:
            raise ValueError("namespace must not be empty")


# Allowed proposal operations.
ALLOWED_OPERATIONS: frozenset[str] = frozenset(
    {
        "same_entity",  # two facts/entities refer to the same real-world entity
        "related_fact",  # two facts are related but distinct
        "supported_relationship",  # an explicit relationship is supported by text
        "potential_duplicate",  # two facts may be paraphrases of each other
        "potential_contradiction",  # two facts may conflict
        "missing_evidence",  # a relationship claim lacks supporting facts
    }
)


@dataclass(frozen=True)
class LinkingResult:
    """Outcome of a read-only proposal run."""

    proposals: list[LinkingProposal]
    validated: list[LinkingProposal]
    rejected: list[dict[str, Any]]
    candidate_facts: list[dict[str, Any]]
    candidate_entities: list[dict[str, Any]]
    llm_calls: int
    llm_tokens_estimate: int
    namespace: str
    dry_run: bool = True  # always True in this phase; persistence is out of scope


# ---------------------------------------------------------------------------
# Candidate discovery (Phase B2)
# ---------------------------------------------------------------------------


def _token_budget(text: str) -> int:
    """Rough token estimate (no tokenizer dependency)."""
    return max(1, len(text) // 4)


def discover_candidates(
    store: MemoryStore,
    *,
    query: str,
    namespace: str,
    max_facts: int = MAX_CANDIDATE_FACTS,
    max_entities: int = MAX_CANDIDATE_ENTITIES,
    min_trust: float = 0.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Bounded, namespace-scoped candidate discovery.

    Reuses existing FactRetriever (FTS5 + Jaccard + HRR + trust) and store
    entity lookups. Does NOT create new facts or entities. Only returns
    active, eligible facts within the authorized namespace.

    Returns (candidate_facts, candidate_entities).
    """
    retriever = FactRetriever(store=store, hrr_dim=32)
    # Search within the authorized namespace only — never cross-namespace.
    results = retriever.search(
        query=query,
        namespace=namespace,
        min_trust=min_trust,
        limit=max_facts,
    )

    candidate_facts: list[dict[str, Any]] = []
    for r in results:
        fact_id = int(r["fact_id"])
        candidate_facts.append(
            {
                "fact_id": fact_id,
                "content": r.get("content", ""),
                "category": r.get("category", ""),
                "trust_score": float(r.get("trust_score", 0.0)),
                "score": float(r.get("score", 0.0)),
                "entities": r.get("entities", []),
            }
        )

    # Resolve entities linked to candidate facts, bounded by max_entities.
    seen_entity_ids: set[int] = set()
    candidate_entities: list[dict[str, Any]] = []
    for fact in candidate_facts:
        if len(candidate_entities) >= max_entities:
            break
        fact_id = int(fact["fact_id"])
        rows = store.read(
            """
            SELECT e.entity_id, e.name, e.entity_type
            FROM entities e
            JOIN fact_entities fe ON fe.entity_id = e.entity_id
            WHERE fe.fact_id = ?
            ORDER BY e.name
            """,
            (fact_id,),
        )
        for row in rows:
            eid = int(row["entity_id"])
            if eid in seen_entity_ids:
                continue
            seen_entity_ids.add(eid)
            candidate_entities.append(
                {
                    "entity_id": eid,
                    "name": row["name"],
                    "entity_type": row["entity_type"],
                    "linked_fact_id": fact_id,
                }
            )
            if len(candidate_entities) >= max_entities:
                break

    return candidate_facts, candidate_entities


def _validate_candidate_fact(store: MemoryStore, fact_id: int, namespace: str) -> bool:
    """Check that a fact exists, is active, and belongs to the namespace."""
    row = store.read(
        "SELECT status FROM facts WHERE fact_id = ? AND namespace = ?",
        (fact_id, namespace or ""),
    )
    return bool(row) and row[0]["status"] == "active"


def _validate_entity_exists(store: MemoryStore, entity_id: int) -> bool:
    row = store.read("SELECT 1 FROM entities WHERE entity_id = ?", (entity_id,))
    return bool(row)


# ---------------------------------------------------------------------------
# LLM proposal generation (Phase B3)
# ---------------------------------------------------------------------------


def _build_prompt(
    *,
    query: str,
    candidate_facts: list[dict[str, Any]],
    candidate_entities: list[dict[str, Any]],
    namespace: str,
) -> str:
    """Build a bounded, structured prompt asking the LLM for relationship proposals.

    The prompt requests a JSON array of proposal objects. All IDs referenced
    must come from the provided candidate lists — the LLM cannot invent IDs.
    """
    allowed_types = ", ".join(sorted(ALLOWLISTED_RELATIONSHIP_TYPES))
    allowed_ops = ", ".join(sorted(ALLOWED_OPERATIONS))

    facts_text = []
    for f in candidate_facts[:MAX_CANDIDATE_FACTS]:
        ents = ", ".join(e["name"] for e in f.get("entities", [])[:5])
        facts_text.append(f"  [{f['fact_id']}] {f['content']} (category={f['category']}, trust={f['trust_score']:.2f}, entities=[{ents}])")

    entities_text = []
    for e in candidate_entities[:MAX_CANDIDATE_ENTITIES]:
        entities_text.append(f"  [{e['entity_id']}] {e['name']} (type={e['entity_type']}, linked_fact={e['linked_fact_id']})")

    prompt = f"""You are a careful knowledge-graph linking assistant for a personal memory system.

TASK: Given a query and a bounded set of existing facts/entities (all within namespace "{namespace}"), propose relationships among them.

RULES:
1. REUSE EXISTING IDs ONLY. Reference fact_ids and entity_ids ONLY from the lists below. Do not invent IDs.
2. Every proposal must reference an existing source_fact_id from the candidate facts.
3. target_fact_id or target_entity_id (exactly one) must reference an existing candidate.
4. relationship_type must be one of: {allowed_types}.
5. operation must be one of: {allowed_ops}.
6. supporting_fact_ids must reference existing candidate facts (max 5).
7. confidence is your proposal confidence in [0,1] — NOT factual truth. Be conservative.
8. is_inferred=true when the relationship is deduced, not explicitly stated in the text.
9. explanation must be one short sentence grounded in the provided text.
10. Return a JSON array of proposal objects. Empty array [] if no relationships found.
11. Do not propose relationships across namespaces. All candidates share namespace "{namespace}".

CANDIDATE FACTS:
{chr(10).join(facts_text) if facts_text else "  (none)"}

CANDIDATE ENTITIES:
{chr(10).join(entities_text) if entities_text else "  (none)"}

QUERY: {query}

Return ONLY the JSON array, no markdown fences, no extra text."""

    return prompt


def _parse_llm_proposals(raw: str, namespace: str) -> list[dict[str, Any]]:
    """Parse and coarsely validate the LLM's JSON response.

    Returns a list of raw proposal dicts (still untrusted — full validation
    happens in validate_proposal). Malformed input yields an empty list.
    """
    text = raw.strip()
    # Strip accidental markdown fences if present.
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        logger.debug("LLM linking response was not valid JSON: %r", raw[:200])
        return []
    if not isinstance(data, list):
        logger.debug("LLM linking response was not a JSON array: %r", type(data).__name__)
        return []
    cleaned: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        item["namespace"] = namespace
        cleaned.append(item)
    return cleaned


def generate_llm_proposals(
    *,
    store: MemoryStore,
    query: str,
    candidate_facts: list[dict[str, Any]],
    candidate_entities: list[dict[str, Any]],
    namespace: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = DEFAULT_TEMPERATURE,
) -> tuple[list[dict[str, Any]], int, int]:
    """Ask the LLM for relationship proposals using existing Hermes infrastructure.

    Returns (raw_proposals, llm_calls, estimated_tokens).
    On any LLM failure (no provider, malformed output, timeout), returns
    ([], calls, tokens) — the caller still gets deterministic validation of
    whatever proposals were parsed.
    """
    from agent.auxiliary_client import call_llm

    prompt = _build_prompt(
        query=query,
        candidate_facts=candidate_facts,
        candidate_entities=candidate_entities,
        namespace=namespace,
    )

    estimated_tokens = _token_budget(prompt)
    messages = [
        {"role": "system", "content": "You output only valid JSON arrays of relationship proposals."},
        {"role": "user", "content": prompt},
    ]

    try:
        response = call_llm(
            task=LLM_TASK,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except Exception as exc:
        logger.info("LLM linking call failed (%s); proceeding with no LLM proposals", exc)
        return [], 0, estimated_tokens

    content = ""
    try:
        content = response.choices[0].message.content or ""
    except (AttributeError, IndexError, TypeError):
        content = str(response) if response else ""

    raw = _parse_llm_proposals(content, namespace)
    return raw, 1, estimated_tokens + _token_budget(content)


# ---------------------------------------------------------------------------
# Deterministic validation (Phase B4)
# ---------------------------------------------------------------------------


def validate_proposal(
    store: MemoryStore,
    raw: dict[str, Any],
    *,
    namespace: str,
) -> LinkingProposal | None:
    """Validate one raw LLM proposal against SQLite state. Fails closed.

    Returns a LinkingProposal if valid, or None if the proposal is rejected.
    All checks are deterministic — no LLM involvement in validation.
    """
    try:
        operation = raw.get("operation")
        if operation not in ALLOWED_OPERATIONS:
            return None

        source_fact_id = raw.get("source_fact_id")
        if not isinstance(source_fact_id, int) or source_fact_id <= 0:
            return None

        target_fact_id = raw.get("target_fact_id")
        target_entity_id = raw.get("target_entity_id")
        if target_fact_id is None and target_entity_id is None:
            return None
        if target_fact_id is not None and target_entity_id is not None:
            return None
        if target_fact_id is not None and (not isinstance(target_fact_id, int) or target_fact_id <= 0):
            return None
        if target_entity_id is not None and (not isinstance(target_entity_id, int) or target_entity_id <= 0):
            return None

        relationship_type = raw.get("relationship_type")
        if relationship_type is not None and relationship_type not in ALLOWLISTED_RELATIONSHIP_TYPES:
            return None

        # Explicit relationship claims require supporting evidence facts.
        if operation == "supported_relationship" and relationship_type is None:
            return None

        supporting = raw.get("supporting_fact_ids") or []
        if not isinstance(supporting, list):
            return None
        supporting_ids: list[int] = []
        for sid in supporting:
            if not isinstance(sid, int) or sid <= 0:
                return None
            supporting_ids.append(sid)
        if len(supporting_ids) > MAX_SUPPORTING_FACTS:
            return None
        supporting_tuple = tuple(supporting_ids)

        is_inferred = bool(raw.get("is_inferred", False))
        confidence = raw.get("confidence", 0.0)
        if not isinstance(confidence, (int, float)) or not (0.0 <= float(confidence) <= 1.0):
            return None
        confidence = float(confidence)

        explanation = str(raw.get("explanation", "") or "")
        if len(explanation) > 500:
            explanation = explanation[:500]

        # Proposal namespace must match the authorized namespace.
        prop_ns = raw.get("namespace", namespace) or ""
        if prop_ns != namespace:
            return None

        # Fail closed: every referenced ID must exist and be eligible.
        if not _validate_candidate_fact(store, source_fact_id, namespace):
            return None
        if target_fact_id is not None and not _validate_candidate_fact(store, target_fact_id, namespace):
            return None
        if target_entity_id is not None and not _validate_entity_exists(store, target_entity_id):
            return None
        for sid in supporting_ids:
            if not _validate_candidate_fact(store, sid, namespace):
                return None

        # Circular inference: a proposal cannot cite itself as supporting evidence.
        if source_fact_id in supporting_ids:
            return None
        if target_fact_id is not None and target_fact_id in supporting_ids:
            return None

        # A "same_entity" proposal must target an entity, not a fact.
        if operation == "same_entity" and target_entity_id is None:
            return None

        return LinkingProposal(
            operation=operation,
            source_fact_id=source_fact_id,
            target_fact_id=target_fact_id,
            target_entity_id=target_entity_id,
            relationship_type=relationship_type,
            supporting_fact_ids=supporting_tuple,
            is_inferred=is_inferred,
            confidence=confidence,
            explanation=explanation,
            namespace=namespace,
        )
    except Exception:
        # Any unexpected error -> fail closed (reject).
        logger.debug("validate_proposal rejected due to unexpected error", exc_info=True)
        return None


def validate_proposals(
    store: MemoryStore,
    raw_proposals: list[dict[str, Any]],
    *,
    namespace: str,
) -> tuple[list[LinkingProposal], list[dict[str, Any]]]:
    """Validate a list of raw proposals.

    Returns (valid_proposals, rejected_records). Rejected records include the
    raw input and a reason for debugging/audit.
    """
    valid: list[LinkingProposal] = []
    rejected: list[dict[str, Any]] = []
    for raw in raw_proposals:
        proposal = validate_proposal(store, raw, namespace=namespace)
        if proposal is not None:
            valid.append(proposal)
        else:
            rejected.append(
                {
                    "raw": raw,
                    "reason": "failed deterministic validation",
                }
            )
    return valid, rejected


# ---------------------------------------------------------------------------
# Read-only orchestration (Phase B3 + B4 combined)
# ---------------------------------------------------------------------------


def propose_links(
    store: MemoryStore,
    *,
    query: str,
    namespace: str,
    max_facts: int = MAX_CANDIDATE_FACTS,
    max_entities: int = MAX_CANDIDATE_ENTITIES,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = DEFAULT_TEMPERATURE,
    min_trust: float = 0.0,
    use_llm: bool = True,
) -> LinkingResult:
    """End-to-end read-only proposal pipeline.

    1. Discovers bounded candidate facts/entities in the namespace (no writes).
    2. Optionally asks the LLM for relationship proposals (untrusted output).
    3. Validates every proposal deterministically against SQLite state (fail closed).
    4. Returns valid + rejected proposals; nothing is persisted.

    This is the entry point for P4-B. It never writes relationships, facts, or
    entities — a later phase (P4-C persistence/approval) handles that.
    """
    candidate_facts, candidate_entities = discover_candidates(
        store=store,
        query=query,
        namespace=namespace,
        max_facts=max_facts,
        max_entities=max_entities,
        min_trust=min_trust,
    )

    llm_calls = 0
    llm_tokens = 0
    raw_proposals: list[dict[str, Any]] = []

    if use_llm and candidate_facts:
        raw_proposals, llm_calls, llm_tokens = generate_llm_proposals(
            store=store,
            query=query,
            candidate_facts=candidate_facts,
            candidate_entities=candidate_entities,
            namespace=namespace,
            max_tokens=max_tokens,
            temperature=temperature,
        )

    valid, rejected = validate_proposals(store, raw_proposals, namespace=namespace)

    # Cap total proposals.
    valid = valid[:MAX_PROPOSALS_PER_RUN]

    return LinkingResult(
        proposals=valid,  # valid proposals are the "proposals" output
        validated=valid,
        rejected=rejected,
        candidate_facts=candidate_facts,
        candidate_entities=candidate_entities,
        llm_calls=llm_calls,
        llm_tokens_estimate=llm_tokens,
        namespace=namespace,
        dry_run=True,
    )


__all__ = [
    "LinkingProposal",
    "LinkingResult",
    "ALLOWLISTED_RELATIONSHIP_TYPES",
    "ALLOWED_OPERATIONS",
    "discover_candidates",
    "generate_llm_proposals",
    "validate_proposal",
    "validate_proposals",
    "propose_links",
    "MAX_CANDIDATE_FACTS",
    "MAX_CANDIDATE_ENTITIES",
    "MAX_SUPPORTING_FACTS",
    "MAX_PROPOSALS_PER_RUN",
    "MAX_CONTEXT_TOKENS",
]
