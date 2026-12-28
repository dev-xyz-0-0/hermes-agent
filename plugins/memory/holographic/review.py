"""Unified LLM-assisted memory review and proposal infrastructure.

P1.4D–F: read-only proposal generation for Holographic Memory review.

Proposes factual trust adjustments, relationships, semantic duplicates,
contradictions, freshness and importance changes. Every output is an
untrusted proposal that must pass deterministic validation before any later
approval-gated mutation. This module NEVER mutates authoritative facts,
trust scores, usefulness scores, or relationships.

Primary principle: Reuse and connect existing facts before proposing changes.
The LLM may reason about semantic relationships and scoring, but it must not
modify persistent memory.

Design constraints (mirroring P4-B / linking.py):
- Python stdlib + existing Holographic infrastructure only.
- No SQLAlchemy, Alembic, new vector DB, or new dependencies.
- No production database/config/schema changes (this module is additive).
- Read-only: no fact/trust/relationship writes happen here.
- Namespace isolation is enforced at every step.
- LLM output is untrusted; validation fails closed.
- Bounded candidate counts and context tokens; no unbounded graph expansion.
- Stale-proposal rejection via fact revision (updated_at) check.
- Idempotent: same inputs produce same proposal set (modulo model output).

Usage pattern:
    from plugins.memory.holographic.review import review_memory, validate_review_proposal
    result = review_memory(store, query="...", namespace="chat_a")
    # result.validated contains read-only proposals; none are persisted.
    # A later approval step applies them via ingest_candidates / update_fact.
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

# Allowlisted review operations.
ALLOWED_REVIEW_OPERATIONS: frozenset[str] = frozenset(
    {
        "trust_proposal",  # propose a trust-score adjustment (evidence-bounded)
        "relationship_proposal",  # propose a relationship between two facts/entities
        "duplicate_proposal",  # propose two facts are paraphrases/duplicates
        "contradiction_proposal",  # propose two facts make mutually exclusive claims
        "freshness_proposal",  # propose a freshness/importance review outcome
        "importance_proposal",  # propose an explicit importance score
    }
)

# Relationship types allowed in relationship_proposal (reuses linking allowlist).
# Imported lazily to avoid a circular import; defined here as a local copy for
# clarity and to keep review.py self-contained.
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

# Bounded discovery / proposal limits (mirrors linking.py philosophy).
MAX_CANDIDATE_FACTS = 20  # max facts surfaced to the LLM per query
MAX_SUPPORTING_FACTS = 5  # max evidence fact IDs per proposal
MAX_REVIEW_PROPOSALS_PER_RUN = 50  # cap total proposals emitted
MAX_CONTEXT_TOKENS = 1200  # rough token budget for the LLM prompt
DEFAULT_TEMPERATURE = 0.0  # deterministic proposals
DEFAULT_MAX_TOKENS = 3000  # output budget for complete structured JSON
DEFAULT_TIMEOUT = 30.0  # seconds

# Task name for call_llm routing. Users configure auxiliary.fact_review.provider
# and auxiliary.fact_review.model (or AUXILIARY_FACT_REVIEW_* env vars) to route
# to their chosen auxiliary model (e.g. NVIDIA Nemotron 3.5 Super).
LLM_TASK = "fact_review"

# Maximum trust adjustment a single trust_proposal may request (prevents
# runaway trust inflation from repeated reviews).
MAX_TRUST_DELTA = 0.2

# Minimum supporting evidence required for a trust_proposal to be valid.
TRUST_PROPOSAL_MIN_SUPPORTING = 1


# ---------------------------------------------------------------------------
# Proposal schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewProposal:
    """One read-only, untrusted memory review proposal.

    All fields are derived from LLM output or deterministic discovery; none
    authorize any write by themselves. A later approval step (P1.4E) decides
    whether to apply via ingest_candidates / update_fact / supersede_fact.
    """

    # Operation type — one of ALLOWED_REVIEW_OPERATIONS.
    operation: str
    # Fact under review (required for every operation).
    fact_id: int
    # Fact revision at review time — the facts.updated_at ISO timestamp.
    # Used for stale-proposal rejection: if the fact has been modified since
    # the proposal was generated, the proposal is rejected.
    revision: str
    # Related fact, if the operation connects two facts (duplicate,
    # contradiction, relationship).
    target_fact_id: int | None = None
    # Related entity, if the operation connects a fact to an entity.
    target_entity_id: int | None = None
    # Relationship type (must be in ALLOWLISTED_RELATIONSHIP_TYPES when set).
    relationship_type: str | None = None
    # Fact IDs that support this proposal (evidence/provenance).
    supporting_fact_ids: tuple[int, ...] = field(default_factory=tuple)
    # Short supporting-text summary, quoted from the evidence facts.
    evidence_text: str = ""
    # Human-readable rationale — one or two sentences grounded in the text.
    rationale: str = ""
    # LLM proposal confidence in [0,1] — NOT factual trust.
    confidence: float = 0.0
    # Namespace this proposal is authorized for (enforced by validation).
    namespace: str = ""

    def __post_init__(self) -> None:
        if not self.operation:
            raise ValueError("operation must not be empty")
        if self.operation not in ALLOWED_REVIEW_OPERATIONS:
            raise ValueError(f"operation {self.operation!r} is not allowed")
        if self.fact_id <= 0:
            raise ValueError("fact_id must be a positive integer")
        if not self.revision:
            raise ValueError("revision must not be empty (fact updated_at timestamp)")
        if self.target_fact_id is not None and self.target_fact_id <= 0:
            raise ValueError("target_fact_id must be a positive integer when set")
        if self.target_entity_id is not None and self.target_entity_id <= 0:
            raise ValueError("target_entity_id must be a positive integer when set")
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
        # A proposal cannot reference itself as supporting evidence.
        if self.fact_id in self.supporting_fact_ids:
            raise ValueError("supporting_fact_ids must not include the source fact_id itself")
        if self.target_fact_id is not None and self.target_fact_id in self.supporting_fact_ids:
            raise ValueError("supporting_fact_ids must not include the target_fact_id itself")
        if self.target_fact_id is not None and self.target_fact_id == self.fact_id:
            raise ValueError("target_fact_id must differ from fact_id")
        # relationship_proposal requires a relationship type.
        if self.operation == "relationship_proposal" and self.relationship_type is None:
            raise ValueError("relationship_proposal requires a relationship_type")
        # duplicate_proposal and contradiction_proposal require a target fact.
        if self.operation in {"duplicate_proposal", "contradiction_proposal"} and self.target_fact_id is None:
            raise ValueError(f"{self.operation} requires a target_fact_id")


@dataclass(frozen=True)
class ReviewResult:
    """Outcome of a read-only review run."""

    proposals: list[ReviewProposal]
    validated: list[ReviewProposal]
    rejected: list[dict[str, Any]]
    candidate_facts: list[dict[str, Any]]
    llm_calls: int
    llm_tokens_estimate: int
    namespace: str
    dry_run: bool = True  # always True in this phase; persistence is out of scope


# ---------------------------------------------------------------------------
# Candidate discovery (P1.4D)
# ---------------------------------------------------------------------------


def _build_candidate_facts(
    store: MemoryStore,
    retriever: FactRetriever,
    *,
    query: str,
    namespace: str,
    max_facts: int = MAX_CANDIDATE_FACTS,
    min_trust: float = 0.0,
) -> list[dict[str, Any]]:
    """Bounded, namespace-scoped candidate facts with current scoring dimensions.

    Reuses FactRetriever.search (FTS5 + Jaccard + HRR + trust) and adds the
    separated-scoring dimensions (usefulness, freshness, importance) as
    shadow components so the LLM can see the full scoring picture.

    Does NOT create or modify any facts. Only returns active, eligible facts
    within the authorized namespace, each annotated with its current
    trust/usefulness/importance and the revision (updated_at) used for
    stale-proposal rejection.
    """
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
                "usefulness_score": float(r.get("usefulness_score", 0.5)),
                "importance_score": float(r.get("importance_score", 0.5)),
                "score": float(r.get("score", 0.0)),
                "revision": r.get("updated_at", "") or r.get("created_at", ""),
                "created_at": r.get("created_at", ""),
                "updated_at": r.get("updated_at", ""),
                "entities": r.get("entities", []),
            }
        )
    return candidate_facts


def _validate_candidate_fact(store: MemoryStore, fact_id: int, namespace: str) -> bool:
    """Check that a fact exists, is active, and belongs to the namespace.

    Requires an explicit non-empty namespace — no fallback to "" — so that
    an unscoped fact can never accidentally match.
    """
    if not namespace:
        return False
    row = store.read(
        "SELECT status, updated_at FROM facts WHERE fact_id = ? AND namespace = ?",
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
# LLM proposal generation (P1.4D)
# ---------------------------------------------------------------------------


def _build_review_prompt(
    *,
    query: str,
    candidate_facts: list[dict[str, Any]],
    namespace: str,
) -> str:
    """Build a bounded, structured prompt asking the LLM for memory review proposals.

    The prompt requests a JSON array of proposal objects. All IDs referenced
    must come from the provided candidate list — the LLM cannot invent IDs.
    The LLM is instructed to abstain when evidence is insufficient.
    """
    allowed_ops = ", ".join(sorted(ALLOWED_REVIEW_OPERATIONS))
    allowed_types = ", ".join(sorted(ALLOWLISTED_RELATIONSHIP_TYPES))

    # --- Prompt budget enforcement (C7): truncate candidates to fit --------
    template = (
        "You are a careful memory-review assistant for a personal knowledge system.\n\n"
        'TASK: Given a query and a bounded set of existing facts (all within namespace "{ns}"), '
        "propose review actions: trust adjustments, relationships, duplicates, contradictions, "
        "freshness and importance reviews.\n\n"
        "RULES:\n"
        "1. REUSE EXISTING IDs ONLY. Reference fact_ids ONLY from the candidate facts below. Do not invent IDs.\n"
        "2. Every proposal must reference an existing fact_id from the candidate facts.\n"
        "3. revision must be the fact's updated_at timestamp exactly as shown below (used for stale rejection).\n"
        "4. operation must be one of: {ops}.\n"
        "5. relationship_type (when set) must be one of: {types}.\n"
        "6. supporting_fact_ids must reference existing candidate facts (max 5), never the fact itself or its target.\n"
        "7. confidence is your proposal confidence in [0,1] — NOT factual truth. Be conservative.\n"
        "8. evidence_text must be a short quote or summary from the supporting facts.\n"
        "9. rationale must be one or two sentences grounded in the provided text.\n"
        "10. Return a JSON array of proposal objects. Empty array [] if no review actions are warranted (abstain when unsure).\n"
        "11. All IDs must be integers, NOT strings.\n"
        "12. duplicate_proposal and contradiction_proposal require a target_fact_id that differs from fact_id.\n"
        "13. relationship_proposal requires a relationship_type and target_fact_id or target_entity_id.\n"
        "14. trust_proposal requires at least one supporting_fact_id and a rationale.\n"
        '15. Do not propose changes across namespaces. All candidates share namespace "{ns}".\n'
        "16. Never propose lowering trust for safety-critical categories (security, safety, critical) without strong evidence.\n\n"
        "OPERATIONS:\n"
        "  - trust_proposal: propose adjusting trust_score for fact_id (requires evidence, bounded delta).\n"
        "  - relationship_proposal: propose a relationship between fact_id and target (fact or entity).\n"
        "  - duplicate_proposal: propose fact_id and target_fact_id say the same thing (paraphrases).\n"
        "  - contradiction_proposal: propose fact_id and target_fact_id make conflicting claims.\n"
        "  - freshness_proposal: propose that fact_id needs a freshness/importance review.\n"
        "  - importance_proposal: propose an explicit importance score for fact_id.\n\n"
        "CANDIDATE FACTS:\n{facts}\n\n"
        "QUERY: {query}\n\n"
        "Return ONLY the JSON array, no markdown fences, no extra text."
    )

    # Rough estimate of fixed overhead (template with placeholders + query)
    overhead_tokens = len(template.format(ns=namespace, ops=allowed_ops, types=allowed_types, facts="", query=query)) // 4
    budget_for_candidates = MAX_CONTEXT_TOKENS - overhead_tokens

    facts_text = []
    facts_tokens_used = 0
    for f in candidate_facts[:MAX_CANDIDATE_FACTS]:
        ents = ", ".join(e["name"] for e in f.get("entities", [])[:5])
        line = (
            f"  [{f['fact_id']}] rev={f['revision']} "
            f"{f['content']} "
            f"(category={f['category']}, trust={f['trust_score']:.2f}, "
            f"usefulness={f['usefulness_score']:.2f}, importance={f['importance_score']:.2f}, "
            f"entities=[{ents}])"
        )
        line_tokens = len(line) // 4
        if facts_tokens_used + line_tokens > budget_for_candidates and facts_text:
            break
        facts_text.append(line)
        facts_tokens_used += line_tokens

    prompt = template.format(
        ns=namespace,
        ops=allowed_ops,
        types=allowed_types,
        facts=chr(10).join(facts_text) if facts_text else "  (none)",
        query=query,
    )
    return prompt


def _coerce_review_ids(obj: Any) -> Any:
    """Coerce string ID fields to ints where provably safe (LLMs may emit "2" instead of 2)."""
    if isinstance(obj, dict):
        result: dict[str, Any] = {}
        for key, value in obj.items():
            if key in ("fact_id", "target_fact_id", "target_entity_id"):
                if isinstance(value, str):
                    try:
                        value = int(value)
                    except (ValueError, TypeError):
                        pass
                elif isinstance(value, float) and value.is_integer():
                    value = int(value)
            elif key == "supporting_fact_ids" and isinstance(value, list):
                coerced = []
                for v in value:
                    if isinstance(v, str):
                        try:
                            v = int(v)
                        except (ValueError, TypeError):
                            pass
                    elif isinstance(v, float) and v.is_integer():
                        v = int(v)
                    coerced.append(v)
                value = coerced
            else:
                value = _coerce_review_ids(value)
            result[key] = value
        return result
    if isinstance(obj, list):
        return [_coerce_review_ids(v) for v in obj]
    return obj


def _parse_review_proposals(raw: str, namespace: str) -> list[dict[str, Any]]:
    """Parse and coarsely validate the LLM's JSON response.

    Returns a list of raw proposal dicts (still untrusted — full validation
    happens in validate_review_proposal). Malformed input yields an empty list.
    """
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        logger.debug("LLM review response was not valid JSON: %r", raw[:200])
        return []
    if not isinstance(data, list):
        logger.debug("LLM review response was not a JSON array: %r", type(data).__name__)
        return []
    cleaned: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        item = _coerce_review_ids(item)
        item["namespace"] = namespace
        cleaned.append(item)
    return cleaned


def generate_review_proposals(
    *,
    store: MemoryStore,
    query: str,
    candidate_facts: list[dict[str, Any]],
    namespace: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = DEFAULT_TEMPERATURE,
    provider: str = None,
    model: str = None,
    timeout: float = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """Ask the LLM for memory review proposals using existing Hermes infrastructure.

    Routes through call_llm(task="fact_review") — the provider/model is
    resolved from config (auxiliary.fact_review.*) or env
    (AUXILIARY_FACT_REVIEW_PROVIDER/MODEL/BASE_URL/API_KEY), falling back to
    auto-detection. No provider or API key is hardcoded.

    Returns (raw_proposals, llm_calls, estimated_tokens).
    On any LLM failure (no provider, malformed output, timeout), returns
    ([], calls, tokens) — the caller still gets deterministic validation of
    whatever proposals were parsed.
    """
    from agent.auxiliary_client import call_llm, extract_content_or_reasoning

    # No candidates -> nothing to review; avoid an LLM call entirely.
    # Mirrors the guard in review_memory (use_llm and candidate_facts).
    if not candidate_facts:
        return [], 0, 0

    prompt = _build_review_prompt(
        query=query,
        candidate_facts=candidate_facts,
        namespace=namespace,
    )

    estimated_tokens = len(prompt) // 4
    messages = [
        {"role": "system", "content": "You output only valid JSON arrays of memory review proposals."},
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
        logger.info("LLM review call failed (%s); proceeding with no LLM proposals", exc)
        return [], 0, estimated_tokens

    # Reasoning models (e.g. Nemotron 3.5 Super) place output in
    # ``reasoning_content`` rather than ``message.content``. Fall back to the
    # structured reasoning fields so proposals are not silently dropped.
    content = extract_content_or_reasoning(response) or ""

    raw = _parse_review_proposals(content, namespace)
    return raw, 1, estimated_tokens + len(content) // 4


# ---------------------------------------------------------------------------
# Deterministic validation (P1.4D)
# ---------------------------------------------------------------------------


def validate_review_proposal(
    store: MemoryStore,
    raw: dict[str, Any],
    *,
    namespace: str,
    allowed_fact_ids: frozenset[int] | None = None,
    allowed_entity_ids: frozenset[int] | None = None,
) -> ReviewProposal | None:
    """Validate one raw LLM review proposal against SQLite state. Fails closed.

    Returns a ReviewProposal if valid, or None if the proposal is rejected.
    All checks are deterministic — no LLM involvement in validation.

    Stale-proposal rejection: the raw proposal's `revision` (updated_at) must
    match the fact's current updated_at in the database. If the fact has been
    modified since the proposal was generated, the proposal is rejected.
    """
    try:
        operation = raw.get("operation")
        if operation not in ALLOWED_REVIEW_OPERATIONS:
            return None

        fact_id = raw.get("fact_id")
        if not isinstance(fact_id, int) or fact_id <= 0:
            return None

        revision = raw.get("revision")
        if not isinstance(revision, str) or not revision:
            return None

        target_fact_id = raw.get("target_fact_id")
        target_entity_id = raw.get("target_entity_id")
        if target_fact_id is None and target_entity_id is None:
            # target not required for trust/freshness/importance proposals
            pass
        else:
            if target_fact_id is not None and target_entity_id is not None:
                return None
            if target_fact_id is not None and (not isinstance(target_fact_id, int) or target_fact_id <= 0):
                return None
            if target_entity_id is not None and (not isinstance(target_entity_id, int) or target_entity_id <= 0):
                return None

        relationship_type = raw.get("relationship_type")
        if relationship_type is not None and relationship_type not in ALLOWLISTED_RELATIONSHIP_TYPES:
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

        confidence = raw.get("confidence", 0.0)
        if not isinstance(confidence, (int, float)) or not (0.0 <= float(confidence) <= 1.0):
            return None
        confidence = float(confidence)

        evidence_text = str(raw.get("evidence_text", "") or "")
        if len(evidence_text) > 1000:
            evidence_text = evidence_text[:1000]

        rationale = str(raw.get("rationale", "") or "")
        if len(rationale) > 1000:
            rationale = rationale[:1000]

        # Proposal namespace must match the authorized namespace.
        prop_ns = raw.get("namespace", namespace) or ""
        if prop_ns != namespace:
            return None

        # --- Stale-proposal rejection (revision check) ----------------------
        # Load the fact's current row (status + updated_at revision) in one query.
        fact_row = store.read(
            "SELECT status, updated_at FROM facts WHERE fact_id = ? AND namespace = ?",
            (fact_id, namespace),
        )
        if not fact_row:
            return None
        if fact_row[0]["status"] != "active":
            return None
        current_revision = fact_row[0]["updated_at"] or ""
        if current_revision != revision:
            # Fact has been modified since the proposal was generated — reject.
            return None

        # Fail closed: every referenced ID must exist and be eligible.
        if target_fact_id is not None and not _validate_candidate_fact(store, target_fact_id, namespace):
            return None
        if target_entity_id is not None and not _validate_entity_authorized(store, target_entity_id, namespace):
            return None
        for sid in supporting_ids:
            if not _validate_candidate_fact(store, sid, namespace):
                return None

        # Candidate allowlisting — every referenced ID must have been presented
        # to the LLM in the candidate set.
        if allowed_fact_ids is not None:
            if fact_id not in allowed_fact_ids:
                return None
            if target_fact_id is not None and target_fact_id not in allowed_fact_ids:
                return None
            for sid in supporting_ids:
                if sid not in allowed_fact_ids:
                    return None
        if allowed_entity_ids is not None and target_entity_id is not None:
            if target_entity_id not in allowed_entity_ids:
                return None

        # No self-references (already enforced in dataclass __post_init__, but
        # re-check here for the raw dict path).
        if target_fact_id is not None and target_fact_id == fact_id:
            return None
        if fact_id in supporting_ids:
            return None
        if target_fact_id is not None and target_fact_id in supporting_ids:
            return None

        # Operation-specific requirements.
        if operation == "relationship_proposal" and relationship_type is None:
            return None
        if operation in {"duplicate_proposal", "contradiction_proposal"} and target_fact_id is None:
            return None
        if operation == "trust_proposal":
            if not supporting_ids:
                return None
            if not rationale:
                return None
        if operation == "importance_proposal" and not rationale:
            return None

        return ReviewProposal(
            operation=operation,
            fact_id=fact_id,
            revision=revision,
            target_fact_id=target_fact_id,
            target_entity_id=target_entity_id,
            relationship_type=relationship_type,
            supporting_fact_ids=tuple(supporting_ids),
            evidence_text=evidence_text,
            rationale=rationale,
            confidence=confidence,
            namespace=namespace,
        )
    except Exception:
        # Any unexpected error -> fail closed (reject).
        logger.debug("validate_review_proposal rejected due to unexpected error", exc_info=True)
        return None


def validate_review_proposals(
    store: MemoryStore,
    raw_proposals: list[dict[str, Any]],
    *,
    namespace: str,
    allowed_fact_ids: frozenset[int] | None = None,
    allowed_entity_ids: frozenset[int] | None = None,
) -> tuple[list[ReviewProposal], list[dict[str, Any]]]:
    """Validate a list of raw proposals.

    Returns (valid_proposals, rejected_records). Rejected records include the
    raw input and a reason for debugging/audit.
    """
    valid: list[ReviewProposal] = []
    rejected: list[dict[str, Any]] = []
    for raw in raw_proposals:
        proposal = validate_review_proposal(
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
# Read-only orchestration (P1.4D)
# ---------------------------------------------------------------------------


def review_memory(
    store: MemoryStore,
    *,
    query: str,
    namespace: str,
    max_facts: int = MAX_CANDIDATE_FACTS,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = DEFAULT_TEMPERATURE,
    min_trust: float = 0.0,
    use_llm: bool = True,
    provider: str = None,
    model: str = None,
    timeout: float = None,
) -> ReviewResult:
    """End-to-end read-only review proposal pipeline.

    1. Discovers bounded candidate facts in the namespace (no writes).
    2. Optionally asks the LLM for review proposals (untrusted output).
    3. Validates every proposal deterministically against SQLite state (fail closed),
       including stale-proposal rejection via fact revision.
    4. Returns valid + rejected proposals; nothing is persisted.

    This is the entry point for P1.4D–F. It never writes facts, trust scores,
    usefulness scores, or relationships — a later approval step handles that.
    """
    candidate_facts = _build_candidate_facts(
        store=store,
        retriever=FactRetriever(store=store, hrr_dim=32),
        query=query,
        namespace=namespace,
        max_facts=max_facts,
        min_trust=min_trust,
    )

    # Build the authorized candidate ID sets for allowlisting.
    allowed_fact_ids = frozenset(int(f["fact_id"]) for f in candidate_facts)
    allowed_entity_ids: frozenset[int] = frozenset()
    for f in candidate_facts:
        for e in f.get("entities", []):
            try:
                allowed_entity_ids = allowed_entity_ids | {int(e.get("entity_id", 0))}
            except (TypeError, ValueError):
                continue

    llm_calls = 0
    llm_tokens = 0
    raw_proposals: list[dict[str, Any]] = []

    if use_llm and candidate_facts:
        raw_proposals, llm_calls, llm_tokens = generate_review_proposals(
            store=store,
            query=query,
            candidate_facts=candidate_facts,
            namespace=namespace,
            max_tokens=max_tokens,
            temperature=temperature,
            provider=provider,
            model=model,
            timeout=timeout,
        )

    valid, rejected = validate_review_proposals(
        store,
        raw_proposals,
        namespace=namespace,
        allowed_fact_ids=allowed_fact_ids,
        allowed_entity_ids=allowed_entity_ids,
    )

    # Cap total proposals.
    valid = valid[:MAX_REVIEW_PROPOSALS_PER_RUN]

    return ReviewResult(
        proposals=valid,
        validated=valid,
        rejected=rejected,
        candidate_facts=candidate_facts,
        llm_calls=llm_calls,
        llm_tokens_estimate=llm_tokens,
        namespace=namespace,
        dry_run=True,
    )
