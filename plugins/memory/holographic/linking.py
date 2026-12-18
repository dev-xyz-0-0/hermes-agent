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
DEFAULT_MAX_TOKENS = (
    3000  # NVIDIA Nemotron is a reasoning model; consumes ~2400 tokens on reasoning before content; budget must leave room for JSON output.
)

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
    """Check that a fact exists, is active, and belongs to the namespace.

    Requires an explicit non-empty namespace — no fallback to "" — so that
    an unscoped fact can never accidentally match.
    """
    if not namespace:
        return False
    row = store.read(
        "SELECT status FROM facts WHERE fact_id = ? AND namespace = ?",
        (fact_id, namespace),
    )
    return bool(row) and row[0]["status"] == "active"


def _validate_entity_authorized(store: MemoryStore, entity_id: int, namespace: str) -> bool:
    """Check that an entity exists AND is linked to at least one active fact
    in the authorized namespace.

    Entities are global rows but become namespace-scoped through their
    fact_entities -> facts (namespace) association. A globally existing entity
    must not be referenceable from a namespace where it has no active facts.
    Fails closed: returns False on any error.
    """
    if not namespace:
        return False
    try:
        row = store.read(
            "SELECT 1 FROM entities e "
            "JOIN fact_entities fe ON fe.entity_id = e.entity_id "
            "JOIN facts f ON f.fact_id = fe.fact_id "
            "WHERE e.entity_id = ? AND f.namespace = ? AND f.status = 'active' "
            "LIMIT 1",
            (entity_id, namespace),
        )
        return bool(row)
    except Exception:
        logger.debug("_validate_entity_authorized failed for entity_id=%s ns=%s", entity_id, namespace, exc_info=True)
        return False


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

    Enforces MAX_CONTEXT_TOKENS by truncating lower-ranked candidates first.
    Truncation is silent in the prompt text but the caller can check
    `len(candidate_facts)` / `len(candidate_entities)` before vs after.
    """
    allowed_types = ", ".join(sorted(ALLOWLISTED_RELATIONSHIP_TYPES))
    allowed_ops = ", ".join(sorted(ALLOWED_OPERATIONS))

    # --- Prompt budget enforcement (C7): truncate candidates to fit --------
    # Reserve tokens for the fixed template + query + output allowance.
    template = (
        "You are a careful knowledge-graph linking assistant for a personal memory system.\n\n"
        'TASK: Given a query and a bounded set of existing facts/entities (all within namespace "{ns}"), propose relationships among them.\n\n'
        "RULES:\n"
        "1. REUSE EXISTING IDs ONLY. Reference fact_ids and entity_ids ONLY from the lists below. Do not invent IDs.\n"
        "2. Every proposal must reference an existing source_fact_id from the candidate facts.\n"
        "3. target_fact_id or target_entity_id (exactly one) must reference an existing candidate.\n"
        "4. relationship_type must be one of: {types}.\n"
        "5. operation must be one of: {ops}.\n"
        "6. supporting_fact_ids must reference existing candidate facts (max 5).\n"
        "7. confidence is your proposal confidence in [0,1] — NOT factual truth. Be conservative.\n"
        "8. is_inferred=true when the relationship is deduced, not explicitly stated in the text.\n"
        "9. explanation must be one short sentence grounded in the provided text.\n"
        "OPERATIONS:\n"
        "  - same_entity: two facts/entities refer to the same real-world entity (target must be an entity_id).\n"
        "  - related_fact: two facts are related but distinct (different topics or aspects).\n"
        "  - supported_relationship: an explicit relationship between two facts, supported by a third evidence fact.\n"
        "  - potential_duplicate: two facts say the same thing in different words (paraphrases). Use when the core meaning is identical.\n"
        "  - potential_contradiction: two facts conflict or make mutually exclusive claims.\n"
        "  - missing_evidence: a relationship claim lacks supporting facts.\n"
        "For symmetric operations (potential_duplicate, potential_contradiction), either direction is acceptable, but prefer the lower fact_id as source.\n"
        "10. Return a JSON array of proposal objects. Empty array [] if no relationships found (abstain when unsure).\n"
        "11. All IDs (source_fact_id, target_fact_id, target_entity_id, supporting_fact_ids) must be integers, NOT strings.\n"
        "12. supporting_fact_ids must NOT include the target_fact_id or source_fact_id itself (no circular/self-supporting evidence).\n"
        '13. Do not propose relationships across namespaces. All candidates share namespace "{ns}".\n\n'
        "CANDIDATE FACTS:\n{facts}\n\n"
        "CANDIDATE ENTITIES:\n{entities}\n\n"
        "QUERY: {query}\n\n"
        "Return ONLY the JSON array, no markdown fences, no extra text."
    )
    # Rough estimate of fixed overhead (template with placeholders + query)
    overhead_tokens = _token_budget(template.format(ns=namespace, types=allowed_types, ops=allowed_ops, facts="", entities="", query=query))
    budget_for_candidates = MAX_CONTEXT_TOKENS - overhead_tokens

    facts_text = []
    facts_tokens_used = 0
    for f in candidate_facts[:MAX_CANDIDATE_FACTS]:
        ents = ", ".join(e["name"] for e in f.get("entities", [])[:5])
        line = f"  [{f['fact_id']}] {f['content']} (category={f['category']}, trust={f['trust_score']:.2f}, entities=[{ents}])"
        line_tokens = _token_budget(line)
        if facts_tokens_used + line_tokens > budget_for_candidates and facts_text:
            break
        facts_text.append(line)
        facts_tokens_used += line_tokens

    # Remaining budget after facts goes to entities.
    budget_for_entities = max(0, budget_for_candidates - facts_tokens_used)
    entities_text = []
    entities_tokens_used = 0
    for e in candidate_entities[:MAX_CANDIDATE_ENTITIES]:
        line = f"  [{e['entity_id']}] {e['name']} (type={e['entity_type']}, linked_fact={e['linked_fact_id']})"
        line_tokens = _token_budget(line)
        if entities_tokens_used + line_tokens > budget_for_entities and entities_text:
            break
        entities_text.append(line)
        entities_tokens_used += line_tokens

    prompt = template.format(
        ns=namespace,
        types=allowed_types,
        ops=allowed_ops,
        facts=chr(10).join(facts_text) if facts_text else "  (none)",
        entities=chr(10).join(entities_text) if entities_text else "  (none)",
        query=query,
    )

    return prompt


def _coerce_scalar_id(value: Any) -> Any:
    """Coerce a single scalar ID value from string/float to int if possible.

    Non-numeric strings are returned unchanged so validation can reject them.
    """
    if isinstance(value, str):
        try:
            return int(value)
        except (ValueError, TypeError):
            return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _coerce_int_ids(obj: Any) -> Any:
    """Coerce string ID fields to ints where provably safe.

    Nemotron (and other LLMs) may emit IDs as JSON strings ("2") instead of
    integers (2).  Deterministic validation requires ints, so coerce here.
    Only numeric strings are converted; non-numeric strings are left as-is so
    validation can reject them.  This is a parse-time normalization, not a
    trust decision — validate_proposal still fails closed on invalid IDs.
    """
    if isinstance(obj, dict):
        result: dict[str, Any] = {}
        for key, value in obj.items():
            if key in (
                "source_fact_id",
                "target_fact_id",
                "target_entity_id",
            ):
                value = _coerce_scalar_id(value)
            elif key == "supporting_fact_ids" and isinstance(value, list):
                value = [_coerce_scalar_id(v) for v in value]
            else:
                value = _coerce_int_ids(value)
            result[key] = value
        return result
    if isinstance(obj, list):
        return [_coerce_int_ids(v) for v in obj]
    return obj


def _parse_llm_proposals(raw: str, namespace: str) -> list[dict[str, Any]]:
    """Parse and coarsely validate the LLM's JSON response.

    Returns a list of raw proposal dicts (still untrusted — full validation
    happens in validate_proposal). Malformed input yields an empty list.

    Numeric-string IDs are coerced to ints (LLMs sometimes emit "2" instead of
    2).  Coercion is best-effort; invalid values are left for validation to
    reject.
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
        item = _coerce_int_ids(item)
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
    provider: str = None,
    model: str = None,
    timeout: float = None,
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
            provider=provider,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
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
    allowed_fact_ids: frozenset[int] | None = None,
    allowed_entity_ids: frozenset[int] | None = None,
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

        # Explicit relationship claims require a relationship type.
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

        # C3: supported_relationship requires at least one supporting evidence fact.
        if operation == "supported_relationship" and not supporting_ids:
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
        if target_entity_id is not None and not _validate_entity_authorized(store, target_entity_id, namespace):
            return None
        for sid in supporting_ids:
            if not _validate_candidate_fact(store, sid, namespace):
                return None

        # C4: Candidate allowlisting — every referenced ID must have been
        # presented to the LLM in the candidate set.
        if allowed_fact_ids is not None:
            if source_fact_id not in allowed_fact_ids:
                return None
            if target_fact_id is not None and target_fact_id not in allowed_fact_ids:
                return None
            for sid in supporting_ids:
                if sid not in allowed_fact_ids:
                    return None
        if allowed_entity_ids is not None and target_entity_id is not None:
            if target_entity_id not in allowed_entity_ids:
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
    allowed_fact_ids: frozenset[int] | None = None,
    allowed_entity_ids: frozenset[int] | None = None,
) -> tuple[list[LinkingProposal], list[dict[str, Any]]]:
    """Validate a list of raw proposals.

    Returns (valid_proposals, rejected_records). Rejected records include the
    raw input and a reason for debugging/audit.
    """
    valid: list[LinkingProposal] = []
    rejected: list[dict[str, Any]] = []
    for raw in raw_proposals:
        proposal = validate_proposal(
            store,
            raw,
            namespace=namespace,
            allowed_fact_ids=allowed_fact_ids,
            allowed_entity_ids=allowed_entity_ids,
        )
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
    provider: str = None,
    model: str = None,
    timeout: float = None,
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

    # C4: Build the authorized candidate ID set for allowlisting.
    allowed_fact_ids = frozenset(int(f["fact_id"]) for f in candidate_facts)
    allowed_entity_ids = frozenset(int(e["entity_id"]) for e in candidate_entities)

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
            provider=provider,
            model=model,
            timeout=timeout,
        )

    valid, rejected = validate_proposals(
        store,
        raw_proposals,
        namespace=namespace,
        allowed_fact_ids=allowed_fact_ids,
        allowed_entity_ids=allowed_entity_ids,
    )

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
