"""P1.4 separated scoring engine for Holographic Memory.

Implements five distinct scoring dimensions:

1. **Factual trust** (``trust_score``) — evidence-backed confidence a fact
   is true. Stored in ``facts.trust_score``, initialized at ``default_trust``
   (0.5), clamped to [0, 1]. Never derived from popularity, retrieval
   frequency, or age.

2. **Retrieval usefulness** (``usefulness_score``) — how helpful a fact has
   proven when served to the user. Updated via feedback (helpful/unhelpful),
   never fed back into trust. Stored in ``facts.usefulness_score``.

3. **Freshness** (computed) — how current a fact is, relative to its
   category's expected stability. Computed at query time from ``updated_at``
   and a category-aware half-life map. Never reduces ``trust_score`` itself;
   only acts as a ranking multiplier.

4. **Importance** (``importance_score``) — category-derived salience, set
   explicitly at insert/update time. Never inferred from retrieval
   frequency. Stored in ``facts.importance_score``.

5. **Query relevance** (computed) — how well a fact matches the current
   query (FTS5 + Jaccard + HRR). Computed in-memory by ``FactRetriever``,
   never stored.

When ``scoring.separated_ranking_enabled`` is false (default), ranking is
byte-for-byte identical to the legacy formula:
    score = relevance * trust_score

When enabled:
    score = relevance * trust * usefulness * freshness * importance

All multipliers default to 1.0 (neutral) when their data is absent, so the
gated path degrades gracefully.

Safety-critical categories (configurable, defaults to {"security", "safety",
"critical"}) are protected from temporal decay — their freshness multiplier
is always 1.0, so aging can never suppress them.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
import logging

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration defaults
# ---------------------------------------------------------------------------

# Default ranking gate — off preserves legacy behavior exactly.
SEPARATED_RANKING_DEFAULT = False

# Default category half-lives in days. 0 = disabled (no decay).
# Stable preferences and fixed identifiers decay very slowly or not at all;
# volatile data decays quickly.
DEFAULT_CATEGORY_HALF_LIFE_DAYS: dict[str, float] = {
    "general": 180.0,
    "user_pref": 365.0,  # stable preferences — slow decay
    "project": 90.0,  # project decisions — medium decay
    "technical": 180.0,  # technical facts — slow decay
    "decision": 180.0,  # decisions — slow decay
    "market_data": 7.0,  # market data — fast decay
    "security": 0.0,  # SAFETY-CRITICAL: no decay ever
    "safety": 0.0,  # SAFETY-CRITICAL: no decay ever
    "critical": 0.0,  # SAFETY-CRITICAL: no decay ever
}

# Categories protected from temporal decay — aging never suppresses them.
SAFETY_CRITICAL_CATEGORIES: frozenset[str] = frozenset({"security", "safety", "critical"})

# Default multiplier when a dimension has no data (e.g. no feedback yet).
NEUTRAL_MULTIPLIER = 1.0

# Clamping bounds for all scores.
TRUST_MIN = 0.0
TRUST_MAX = 1.0


def _clamp_score(value: float) -> float:
    """Clamp a score to [0, 1]."""
    return max(TRUST_MIN, min(TRUST_MAX, value))


def _parse_timestamp(ts: str | None) -> datetime | None:
    """Parse an ISO-format timestamp from SQLite, or return None."""
    if not ts:
        return None
    try:
        if isinstance(ts, str):
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        else:
            dt = ts
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def compute_freshness_multiplier(
    fact: dict,
    category_half_life_days: dict[str, float] | None = None,
    now: datetime | None = None,
) -> float:
    """Compute the freshness multiplier for a fact.

    Category-aware: each category has its own half-life. Safety-critical
    categories (security, safety, critical) always return 1.0 — aging can
    never suppress them.

    The freshness multiplier is a ranking factor only; it never modifies
    the stored ``trust_score``.

    Returns 1.0 when decay is disabled for the category, when the timestamp
    is missing, or when the fact is brand-new.
    """
    if now is None:
        now = datetime.now(timezone.utc)

    if category_half_life_days is None:
        category_half_life_days = DEFAULT_CATEGORY_HALF_LIFE_DAYS

    category = fact.get("category", "general") or "general"

    # Safety-critical categories are never subject to decay.
    if category in SAFETY_CRITICAL_CATEGORIES:
        return NEUTRAL_MULTIPLIER

    half_life = category_half_life_days.get(category, DEFAULT_CATEGORY_HALF_LIFE_DAYS["general"])
    if not half_life or half_life <= 0:
        return NEUTRAL_MULTIPLIER

    ts = _parse_timestamp(fact.get("updated_at") or fact.get("created_at"))
    if ts is None:
        return NEUTRAL_MULTIPLIER

    age_days = (now - ts).total_seconds() / 86400.0
    if age_days < 0:
        return NEUTRAL_MULTIPLIER

    # Exponential decay: 0.5^(age_days / half_life)
    return math.pow(0.5, age_days / half_life)


def compute_combined_score(
    relevance: float,
    trust: float,
    usefulness: float = NEUTRAL_MULTIPLIER,
    freshness: float = NEUTRAL_MULTIPLIER,
    importance: float = NEUTRAL_MULTIPLIER,
) -> float:
    """Compute the combined ranking score from the five dimensions.

    All inputs are expected in [0, 1] (relevance may be [0, 1] from the
    existing FTS/Jaccard/HRR pipeline). The product is clamped to [0, 1].

    Legacy formula (gate off): score = relevance * trust
    Separated formula (gate on): score = relevance * trust * usefulness * freshness * importance
    """
    score = relevance * trust * usefulness * freshness * importance
    return _clamp_score(score)


class ScoringEngine:
    """Computes separated scoring dimensions and combined ranking scores.

    Usage::

        engine = ScoringEngine(
            category_half_life_days={...},
            safety_critical_categories={...},
        )
        score = engine.score_fact(relevance=0.8, fact=fact_dict)
    """

    def __init__(
        self,
        category_half_life_days: dict[str, float] | None = None,
        safety_critical_categories: frozenset[str] | None = None,
        now: datetime | None = None,
    ):
        self.category_half_life_days = dict(category_half_life_days or DEFAULT_CATEGORY_HALF_LIFE_DAYS)
        self.safety_critical_categories = safety_critical_categories or SAFETY_CRITICAL_CATEGORIES
        self._now_override = now

    def _now(self) -> datetime:
        if self._now_override is not None:
            return self._now_override
        return datetime.now(timezone.utc)

    def trust_multiplier(self, fact: dict) -> float:
        """Factual trust multiplier from the stored ``trust_score``."""
        return _clamp_score(float(fact.get("trust_score", 0.5)))

    def usefulness_multiplier(self, fact: dict) -> float:
        """Retrieval usefulness multiplier from stored ``usefulness_score``.

        Returns ``NEUTRAL_MULTIPLIER`` when no feedback has been recorded —
        i.e. the stored value is the insert default (0.5) or absent — so facts
        without feedback are not penalized in ranking. Trust keeps its actual
        stored value because 0.5 is a meaningful starting trust.
        """
        value = fact.get("usefulness_score", 0.5)
        if value is None or value == 0.5:
            return NEUTRAL_MULTIPLIER
        return _clamp_score(float(value))

    def importance_multiplier(self, fact: dict) -> float:
        """Importance multiplier from stored ``importance_score``.

        Returns ``NEUTRAL_MULTIPLIER`` when no explicit importance has been
        set — i.e. the stored value is the insert default (0.5) or absent — so
        facts without explicit importance are not penalized in ranking.
        """
        value = fact.get("importance_score", 0.5)
        if value is None or value == 0.5:
            return NEUTRAL_MULTIPLIER
        return _clamp_score(float(value))

    def freshness_multiplier(self, fact: dict) -> float:
        """Category-aware freshness multiplier (never modifies trust_score)."""
        return compute_freshness_multiplier(
            fact,
            category_half_life_days=self.category_half_life_days,
            now=self._now(),
        )

    def score_fact(
        self,
        relevance: float,
        fact: dict,
        separated: bool = False,
    ) -> dict[str, float]:
        """Score a single fact, returning all dimensions plus the combined score.

        Args:
            relevance: Query relevance (FTS/Jaccard/HRR), in [0, 1].
            fact: Fact dict with stored scoring columns.
            separated: If True, use the separated formula; if False, use
                the legacy formula (relevance * trust only).

        Returns:
            Dict with keys: relevance, trust, usefulness, freshness,
            importance, combined.
        """
        trust = self.trust_multiplier(fact)
        usefulness = self.usefulness_multiplier(fact)
        importance = self.importance_multiplier(fact)
        freshness = self.freshness_multiplier(fact)

        if separated:
            combined = compute_combined_score(
                relevance=relevance,
                trust=trust,
                usefulness=usefulness,
                freshness=freshness,
                importance=importance,
            )
        else:
            # Legacy: relevance * trust only, all other multipliers neutral.
            combined = compute_combined_score(
                relevance=relevance,
                trust=trust,
                usefulness=NEUTRAL_MULTIPLIER,
                freshness=NEUTRAL_MULTIPLIER,
                importance=NEUTRAL_MULTIPLIER,
            )

        return {
            "relevance": _clamp_score(relevance),
            "trust": trust,
            "usefulness": usefulness,
            "freshness": freshness,
            "importance": importance,
            "combined": combined,
        }

    def score_facts(
        self,
        scored_facts: list[tuple[float, dict]],
        separated: bool = False,
    ) -> list[dict[str, float]]:
        """Score multiple (relevance, fact) pairs.

        Returns a list of per-fact scoring dicts (same order as input).
        """
        return [self.score_fact(relevance, fact, separated=separated) for relevance, fact in scored_facts]
