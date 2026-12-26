"""L4 Holographic Memory injection for adaptive context compression.

Separates durable knowledge (L4) from active conversation context (L0-L3).
Retrieves only task-relevant memory facts, applies a configurable token
budget, deduplicates against the rolling checkpoint, and preserves strict
namespace isolation.

All behavior is opt-in: enabled via config ``compression.memory_context.enabled``.
When memory is disabled or unavailable, the injector returns empty context
and the conversation proceeds unchanged.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Set

from agent.memory_manager import build_memory_context_block
from agent.model_metadata import estimate_tokens_rough
from agent.rolling_summary import RollingCheckpoint, estimate_checkpoint_tokens

logger = logging.getLogger(__name__)

# Default maximum tokens for injected memory context (L4).
DEFAULT_MAX_INJECTION_TOKENS = 2_000

# Common section headers in rolling checkpoint text — used for dedup matching.
_CHECKPOINT_SECTION_RE = re.compile(
    r"^\s*##\s+(?:Objective|Constraints|Progress|Done|In Progress|Blocked|"
    r"Key Decisions|Relevant Files|Next Steps|Critical Context|User Constraints|"
    r"Confirmed Decisions|Completed Work|Verified Findings|Modified Files|"
    r"Pending Tasks|Unresolved Errors|Artifact References|Next Action)\b",
    re.IGNORECASE | re.MULTILINE,
)

# Whitespace collapse for dedup comparison.
_WS_RE = re.compile(r"\s+")


@dataclass
class MemoryContextBudget:
    """Per-session memory injection budget.

    Attributes:
        enabled: Whether L4 memory injection is active.
        max_injection_tokens: Maximum estimated tokens for injected memory.
        deduplicate: Whether to suppress facts already in the rolling checkpoint.
    """

    enabled: bool = False
    max_injection_tokens: int = DEFAULT_MAX_INJECTION_TOKENS
    deduplicate: bool = True


@dataclass
class MemoryContextResult:
    """Result of L4 memory context injection.

    Attributes:
        context_text: Formatted memory context (may be empty).
        tokens: Estimated token count of the returned context.
        fact_count: Number of facts included.
        truncated: Whether the result was truncated to fit the budget.
        skipped_reason: Why injection was skipped (disabled, unavailable, etc.).
    """

    context_text: str = ""
    tokens: int = 0
    fact_count: int = 0
    truncated: bool = False
    skipped_reason: Optional[str] = None


def _normalize(text: str) -> str:
    """Normalize text for dedup comparison (lowercase, collapse whitespace)."""
    return _WS_RE.sub(" ", text or "").strip().lower()


def _extract_checkpoint_keywords(checkpoint: Optional[RollingCheckpoint]) -> Set[str]:
    """Extract significant keywords from a rolling checkpoint for dedup matching.

    Returns a set of lowercase tokens (3+ chars) from checkpoint fields.
    """
    if checkpoint is None or checkpoint.is_empty():
        return set()
    text_parts = [
        checkpoint.objective,
        checkpoint.next_action,
        *checkpoint.completed_work,
        *checkpoint.verified_findings,
        *checkpoint.modified_files,
        *checkpoint.pending_tasks,
        *checkpoint.unresolved_errors,
        *checkpoint.artifact_references,
        *checkpoint.user_constraints,
        *checkpoint.confirmed_decisions,
    ]
    combined = " ".join(p for p in text_parts if p)
    if not combined:
        return set()
    # Split on non-alphanumeric, keep tokens >= 3 chars.
    tokens = re.findall(r"[A-Za-z0-9_]{3,}", combined)
    return {t.lower() for t in tokens}


def _fact_overlaps_checkpoint(fact_content: str, checkpoint_keywords: Set[str]) -> bool:
    """Return True if a fact's content shares significant keywords with the checkpoint."""
    if not checkpoint_keywords:
        return False
    fact_tokens = set(re.findall(r"[A-Za-z0-9_]{3,}", fact_content.lower()))
    overlap = fact_tokens & checkpoint_keywords
    # Consider it a duplicate if at least 2 significant keywords overlap,
    # or if any very distinctive token (file path, error code) overlaps.
    return len(overlap) >= 2


class MemoryContextInjector:
    """Retrieves and formats L4 holographic memory for injection into context.

    The injector is session-scoped and namespace-isolated: it delegates all
    retrieval to the active MemoryProvider (typically HolographicMemoryProvider),
    which already enforces per-session/per-chat namespace scoping through its
    trusted RetrievalScope. The injector never constructs queries from untrusted
    input and never bypasses provider-level scope enforcement.

    Usage:
        injector = MemoryContextInjector(
            memory_manager=memory_manager,
            budget=MemoryContextBudget(enabled=True, max_injection_tokens=2000),
            rolling_manager=rolling_manager,
        )
        result = injector.inject(query=user_message, session_id=session_id)
        # result.context_text is safe to append to the user message block.
    """

    def __init__(
        self,
        *,
        memory_manager: Any = None,
        budget: Optional[MemoryContextBudget] = None,
        rolling_manager: Any = None,
        session_id: Optional[str] = None,
    ):
        self.memory_manager = memory_manager
        self.budget = budget or MemoryContextBudget()
        self.rolling_manager = rolling_manager
        self.session_id = session_id or ""
        self._checkpoint_cache: Optional[RollingCheckpoint] = None
        self._checkpoint_keywords_cache: Set[str] = set()

    # ------------------------------------------------------------------
    # Checkpoint access (for dedup)
    # ------------------------------------------------------------------

    def _load_checkpoint(self) -> Optional[RollingCheckpoint]:
        """Load the rolling checkpoint, cached per injector instance."""
        if self.rolling_manager is None:
            return None
        if self._checkpoint_cache is None:
            try:
                self._checkpoint_cache = self.rolling_manager.load()
            except Exception:  # pragma: no cover - defensive
                logger.debug("Failed to load rolling checkpoint for dedup", exc_info=True)
                self._checkpoint_cache = RollingCheckpoint()
        return self._checkpoint_cache

    def _compute_checkpoint_keywords(self) -> Set[str]:
        if not self._checkpoint_keywords_cache:
            cp = self._load_checkpoint()
            self._checkpoint_keywords_cache = _extract_checkpoint_keywords(cp)
        return self._checkpoint_keywords_cache

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def _has_holographic_provider(self) -> bool:
        """Return True if the holographic provider is registered and available."""
        if self.memory_manager is None:
            return False
        try:
            return "holographic" in self.memory_manager.provider_names
        except Exception:  # pragma: no cover - defensive
            return False

    def _retrieve_memory(self, query: str) -> str:
        """Retrieve raw memory context from the active provider.

        Delegates to MemoryManager.prefetch_all(), which calls each
        provider's prefetch(). The holographic provider enforces namespace
        isolation via its trusted RetrievalScope. Returns "" on any failure.
        """
        if self.memory_manager is None:
            return ""
        if not self._has_holographic_provider():
            return ""
        try:
            raw = self.memory_manager.prefetch_all(query, session_id=self.session_id) or ""
        except Exception:  # pragma: no cover - defensive
            logger.debug("Memory prefetch failed for session %s", self.session_id, exc_info=True)
            return ""
        return raw

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def inject(self, *, query: str) -> MemoryContextResult:
        """Inject L4 memory context for the given query.

        Returns a MemoryContextResult with:
          - context_text: fenced memory block (or empty)
          - tokens: estimated token count
          - fact_count: number of facts included
          - truncated: whether the result was truncated
          - skipped_reason: why injection was skipped, if any
        """
        # Disabled — opt-in default preserves legacy behavior.
        if not self.budget.enabled:
            return MemoryContextResult(skipped_reason="disabled")

        # No memory manager or no holographic provider — unavailable.
        if self.memory_manager is None or not self._has_holographic_provider():
            return MemoryContextResult(skipped_reason="unavailable")

        # Empty query — nothing to match against.
        if not query or not query.strip():
            return MemoryContextResult(skipped_reason="empty_query")

        # Retrieve raw memory context.
        raw = self._retrieve_memory(query)
        if not raw or not raw.strip():
            return MemoryContextResult(skipped_reason="no_recall")

        # Build the fenced block (same format as build_memory_context_block).
        context_text = build_memory_context_block(raw)
        if not context_text:
            return MemoryContextResult(skipped_reason="empty_block")

        # Deduplicate against rolling checkpoint if enabled.
        if self.budget.deduplicate:
            context_text, deduped = self._deduplicate(context_text)
            if not deduped and not context_text.strip():
                return MemoryContextResult(skipped_reason="fully_deduped")

        # Enforce token budget by omitting whole facts (never truncating).
        tokens = estimate_tokens_rough(context_text)
        omitted = False
        if tokens > self.budget.max_injection_tokens:
            before = context_text
            context_text = self._truncate_to_budget(context_text, self.budget.max_injection_tokens)
            tokens = estimate_tokens_rough(context_text)
            omitted = context_text != before

        # Count facts heuristically (lines inside the fence).
        fact_count = max(0, context_text.count("\n") // 2)

        return MemoryContextResult(
            context_text=context_text,
            tokens=tokens,
            fact_count=fact_count,
            truncated=omitted,
        )

    # ------------------------------------------------------------------
    # Dedup
    # ------------------------------------------------------------------

    def _deduplicate(self, context_text: str) -> tuple[str, bool]:
        """Remove memory facts already represented in the rolling checkpoint.

        Returns (deduplicated_text, any_kept). The fence wrapper is preserved;
        only fact lines inside are filtered. A fact is suppressed when its
        content shares significant keywords with checkpoint fields.
        """
        if not self.budget.deduplicate:
            return context_text, True

        checkpoint_keywords = self._compute_checkpoint_keywords()
        if not checkpoint_keywords:
            return context_text, True

        # Extract lines between fence tags.
        lines = context_text.split("\n")
        kept_lines: List[str] = []
        in_body = False
        any_kept = False

        for line in lines:
            if line.strip() in ("<memory-context>", "</memory-context>"):
                kept_lines.append(line)
                in_body = line.strip() == "<memory-context>"
                continue
            if line.startswith("[System note:"):
                kept_lines.append(line)
                continue
            if not in_body:
                kept_lines.append(line)
                continue
            # Body line — check for dedup.
            if _fact_overlaps_checkpoint(line, checkpoint_keywords):
                logger.debug("Suppressing memory fact already in checkpoint: %.80s", line)
                continue
            kept_lines.append(line)
            any_kept = True

        return "\n".join(kept_lines), any_kept

    # ------------------------------------------------------------------
    # Budget truncation
    # ------------------------------------------------------------------

    def _truncate_to_budget(self, text: str, max_tokens: int) -> str:
        """Omit whole body lines to fit within max_tokens, preserving fence tags.

        Never silently truncates individual fact lines. Lines that would
        exceed the budget are dropped entirely; the fact remains retrievable
        via explicit fact_store get access.
        """
        lines = text.split("\n")
        # Always keep the opening fence and system note.
        header: List[str] = []
        body: List[str] = []
        footer: List[str] = []

        state = "header"
        for line in lines:
            if state == "header":
                header.append(line)
                if line.strip() == "<memory-context>":
                    state = "body"
                continue
            if state == "body":
                if line.strip() == "</memory-context>":
                    state = "footer"
                    footer.append(line)
                    continue
                body.append(line)
                continue
            footer.append(line)

        # Greedy: keep whole body lines until the budget is reached.
        # Omit lines that don't fit rather than truncating them.
        kept_body: List[str] = []
        for line in body:
            trial = "\n".join(header + kept_body + [line] + footer)
            if estimate_tokens_rough(trial) > max_tokens:
                continue
            kept_body.append(line)

        result = "\n".join(header + kept_body + footer)

        # If nothing fit, return just the fence + note (no silent truncation).
        return result

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def status(self) -> dict:
        """Return diagnostic status for the /context diagnose command."""
        cp = self._load_checkpoint()
        return {
            "enabled": self.budget.enabled,
            "max_injection_tokens": self.budget.max_injection_tokens,
            "deduplicate": self.budget.deduplicate,
            "holographic_provider": self._has_holographic_provider(),
            "session_id": self.session_id,
            "checkpoint_present": cp is not None and not cp.is_empty(),
            "checkpoint_tokens": estimate_checkpoint_tokens(cp) if cp else 0,
        }


def load_memory_context_budget(config: Optional[dict]) -> MemoryContextBudget:
    """Build a MemoryContextBudget from a hermes config dict.

    Reads ``compression.memory_context.*`` keys:
      - enabled (bool)
      - max_injection_tokens (int)
      - deduplicate (bool)
    """
    if not config:
        return MemoryContextBudget(enabled=False)

    mem_cfg = config.get("compression", {}).get("memory_context", {})
    if not isinstance(mem_cfg, dict):
        return MemoryContextBudget(enabled=False)

    return MemoryContextBudget(
        enabled=bool(mem_cfg.get("enabled", False)),
        max_injection_tokens=int(mem_cfg.get("max_injection_tokens", DEFAULT_MAX_INJECTION_TOKENS)),
        deduplicate=bool(mem_cfg.get("deduplicate", True)),
    )


__all__ = [
    "MemoryContextBudget",
    "MemoryContextInjector",
    "MemoryContextResult",
    "load_memory_context_budget",
    "DEFAULT_MAX_INJECTION_TOKENS",
]
