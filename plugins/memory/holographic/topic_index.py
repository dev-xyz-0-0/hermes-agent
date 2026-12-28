"""
P2.2 — Topic indexing / Maps of Content: dataclasses and deterministic
assignment logic.

This module is pure logic: it defines the topic dataclasses, validation
helpers, and the deterministic fact→topic assignment rules. It performs NO
database writes itself. All persistence lives in `MemoryStore` (store.py),
which calls into this module.

Design constraints (from P2.1):
- Deterministic: same facts + same topics → same assignments every time.
- Namespace-isolated: every operation carries an explicit namespace.
- Fail-closed: invalid topic_id / topic_type / namespace raises.
- No LLM involvement.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

# topic_id: colon-separated segments, each segment lowercase alphanumeric +
# optional internal hyphens (not leading/trailing), e.g. "proj:hermes-agent".
_TOPIC_ID_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(:[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")

_TOPIC_TYPES = frozenset({"project", "concept", "tool", "preference"})

# Deterministic category → topic_type mapping. A fact's `category` field
# suggests which topic *type* it is a candidate for, but assignment still
# requires keyword/tag/entity/FTS5 evidence.
_CATEGORY_TO_TOPIC_TYPE = {
    "project": "project",
    "tool": "tool",
    "user_pref": "preference",
    "preference": "preference",
    "general": None,  # no type hint; rely on tags/keywords/FTS5 only
    "decision": "concept",
    "concept": "concept",
}


class TopicError(Exception):
    """Base class for topic errors."""


class TopicNotFoundError(TopicError):
    """Requested topic does not exist in the namespace."""


class NamespaceMismatchError(TopicError):
    """Cross-namespace topic/fact reference."""


class InvalidTopicIdError(TopicError):
    """topic_id failed format validation."""


class InvalidTopicTypeError(TopicError):
    """topic_type not in the allowlist."""


@dataclass(frozen=True)
class Topic:
    topic_id: str
    topic_type: str
    name: str
    path: str
    namespace: str
    parent_topic_id: Optional[str] = None
    keywords: tuple[str, ...] = ()
    entity_keywords: tuple[str, ...] = ()
    fact_ids: tuple[int, ...] = ()
    dirty: bool = True
    compiled_at: Optional[str] = None
    created_at: Optional[str] = None


@dataclass(frozen=True)
class TopicAssignment:
    topic_id: str
    fact_id: int
    assignment_method: str  # "category" | "tag" | "entity" | "fts5" | "explicit"
    confidence: float  # 0.0-1.0, deterministic


@dataclass(frozen=True)
class TopicCompileResult:
    topic_id: str
    namespace: str
    facts_before: int
    facts_after: int
    added: tuple[int, ...]
    removed: tuple[int, ...]
    dirty: bool
    compiled_at: str


@dataclass(frozen=True)
class MapOfContent:
    namespace: str
    topics: tuple[Topic, ...]
    root_topics: tuple[str, ...]  # topic_ids with no parent
    leaf_topics: tuple[str, ...]  # topic_ids with no children
    total_facts: int  # distinct fact count across topics
    dirty_topics: tuple[str, ...]  # topic_ids still dirty


@dataclass(frozen=True)
class TopicDiscoveryResult:
    namespace: str
    topics: tuple[Topic, ...]
    total_topics: int


def validate_topic_id(topic_id: str) -> None:
    """Raise InvalidTopicIdError if topic_id is not a valid identifier."""
    if not isinstance(topic_id, str) or not topic_id:
        raise InvalidTopicIdError("topic_id must be a non-empty string")
    if not _TOPIC_ID_RE.fullmatch(topic_id):
        raise InvalidTopicIdError(
            f"topic_id must match ^[a-z0-9]([-a-z0-9]*[a-z0-9])?(:[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$ (got {topic_id!r})"
        )


def validate_topic_type(topic_type: str) -> None:
    """Raise InvalidTopicTypeError if topic_type is not allowlisted."""
    if topic_type not in _TOPIC_TYPES:
        raise InvalidTopicTypeError(f"topic_type must be one of {sorted(_TOPIC_TYPES)} (got {topic_type!r})")


def validate_path_for_type(path: str, topic_type: str) -> None:
    """Raise InvalidTopicTypeError if path does not start with <topic_type>/."""
    if not path or not path.startswith(f"{topic_type}/"):
        raise InvalidTopicTypeError(f"path must start with '{topic_type}/' (got {path!r})")


def validate_namespace(namespace: str) -> None:
    """Namespace is required; None is never interpreted as unrestricted."""
    if namespace is None:
        raise ValueError("namespace is required; namespace=None is not unrestricted access")


def _keywords(text: str) -> tuple[str, ...]:
    """Lowercase, deduplicated, order-preserving keyword tokens from text."""
    seen: set[str] = set()
    out: list[str] = []
    for token in re.split(r"[^a-z0-9]+", (text or "").lower()):
        token = token.strip()
        if token and token not in seen:
            seen.add(token)
            out.append(token)
    return tuple(out)


def validate_topic(topic: Topic) -> None:
    """Fail-closed validation of a Topic dataclass."""
    validate_topic_id(topic.topic_id)
    validate_topic_type(topic.topic_type)
    validate_path_for_type(topic.path, topic.topic_type)
    validate_namespace(topic.namespace)
    if topic.parent_topic_id is not None:
        validate_topic_id(topic.parent_topic_id)


def topic_type_for_category(category: str) -> Optional[str]:
    """Deterministic hint: map a fact category to a topic type, or None."""
    return _CATEGORY_TO_TOPIC_TYPE.get((category or "general").strip().lower())


def compute_assignments(
    *,
    fact_id: int,
    fact_category: str,
    fact_tags: str,
    fact_content: str,
    fact_entities: Sequence[str],
    topics: Sequence[Topic],
) -> tuple[TopicAssignment, ...]:
    """
    Deterministically compute which topics a fact should be assigned to.

    Rules (in priority order, each independently additive):
    1. explicit — not produced here; callers pass pre-computed explicit
       assignments separately (topic_assign).
    2. category — fact category hints at topic_type; match topics of that
       type whose keywords appear in the fact content/tags/entities.
    3. tag — any fact tag token matches a topic keyword.
    4. entity — any fact entity matches a topic entity_keyword.
    5. fts5 — any topic keyword token appears in the fact content.

    Returns a deduplicated tuple of TopicAssignment, sorted by topic_id then
    assignment_method for deterministic ordering.
    """
    content_keywords = _keywords(fact_content)
    tag_keywords = _keywords(fact_tags)
    entity_keywords_lower = tuple(e.lower() for e in fact_entities)

    category_hint = topic_type_for_category(fact_category)

    assignments: list[TopicAssignment] = []

    for topic in topics:
        # Category hint: only consider topics whose type matches the hint.
        if category_hint is not None and topic.topic_type != category_hint:
            continue

        topic_keywords = set(topic.keywords)
        topic_entity_keywords = set(topic.entity_keywords)

        matched_methods: list[str] = []
        confidence = 0.0

        # Tag match.
        if topic_keywords & set(tag_keywords):
            matched_methods.append("tag")
            confidence = max(confidence, 0.8)

        # Entity match.
        if topic_entity_keywords & set(entity_keywords_lower):
            matched_methods.append("entity")
            confidence = max(confidence, 0.85)

        # FTS5/content keyword match.
        if topic_keywords & set(content_keywords):
            matched_methods.append("fts5")
            confidence = max(confidence, 0.7)

        # Category hint without keyword evidence → weak category match.
        if not matched_methods and category_hint is not None and topic.topic_type == category_hint:
            matched_methods.append("category")
            confidence = 0.6

        for method in matched_methods:
            assignments.append(
                TopicAssignment(
                    topic_id=topic.topic_id,
                    fact_id=fact_id,
                    assignment_method=method,
                    confidence=confidence,
                )
            )

    # Deterministic ordering.
    assignments.sort(key=lambda a: (a.topic_id, a.assignment_method))
    return tuple(assignments)


__all__ = [
    "Topic",
    "TopicAssignment",
    "TopicCompileResult",
    "MapOfContent",
    "TopicDiscoveryResult",
    "TopicError",
    "TopicNotFoundError",
    "NamespaceMismatchError",
    "InvalidTopicIdError",
    "InvalidTopicTypeError",
    "validate_topic_id",
    "validate_topic_type",
    "validate_path_for_type",
    "validate_namespace",
    "validate_topic",
    "topic_type_for_category",
    "compute_assignments",
]
