"""Token-based output budgets for tool results.

Prevents large tool responses from dominating conversation history by
assigning a maximum inline token budget per tool category. Oversized
results are externalized to the artifact store (see context_artifacts.py)
instead of being injected verbatim into the model request.

Budgets are expressed in estimated tokens (roughly 4 chars/token via
estimate_tokens_rough) so they align with the context compressor's
token accounting.

All behavior is opt-in: enabled via config `compression.tool_output.enabled`.
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, Optional

from agent.model_metadata import estimate_tokens_rough

logger = logging.getLogger(__name__)

# Default maximum inline tokens per tool category.  These are tuning
# values, not hard requirements — they come from config at runtime.
DEFAULT_OUTPUT_BUDGETS: Dict[str, int] = {
    "shell": 2_000,
    "source_code": 4_000,
    "rpc": 2_000,
    "web": 3_000,
    "memory": 1_500,
    "default": 2_000,
}

# Known tool-name -> category mappings.  Unknown tools fall back to
# "default".  Extend via config or by registering additional mappings.
DEFAULT_TOOL_CATEGORIES: Dict[str, str] = {
    # Shell / terminal
    "terminal": "shell",
    "execute_code": "shell",
    "bash": "shell",
    "run_command": "shell",
    # Source code
    "read_file": "source_code",
    "write_file": "source_code",
    "patch": "source_code",
    "grep": "source_code",
    "glob": "source_code",
    # RPC / blockchain
    "rpc_query": "rpc",
    "blockchain_query": "rpc",
    "eth_call": "rpc",
    "web3": "rpc",
    # Web retrieval
    "web_search": "web",
    "web_fetch": "web",
    "firecrawl": "web",
    "browser_navigate": "web",
    # Memory retrieval
    "memory_search": "memory",
    "memory_retrieve": "memory",
    "holographic_query": "memory",
}


@dataclass
class ToolOutputBudget:
    """Per-tool-category output budget enforcement.

    Attributes:
        enabled: Whether budget enforcement is active.
        default_max_tokens: Fallback budget for unknown categories.
        budgets: Per-category maximum inline tokens.
        tool_categories: Tool name -> category name mapping.
    """

    enabled: bool = False
    default_max_tokens: int = 2_000
    budgets: Dict[str, int] = field(default_factory=lambda: dict(DEFAULT_OUTPUT_BUDGETS))
    tool_categories: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_TOOL_CATEGORIES))

    def category_for_tool(self, tool_name: str) -> str:
        """Return the category name for a tool, or "default" if unknown."""
        return self.tool_categories.get(tool_name, "default")

    def max_tokens_for_tool(self, tool_name: str) -> int:
        """Return the maximum inline tokens allowed for a tool's result."""
        if not self.enabled:
            return float("inf")
        category = self.category_for_tool(tool_name)
        return self.budgets.get(category, self.default_max_tokens)

    def estimate_tokens(self, text: str) -> int:
        """Estimate token count for a text string."""
        return estimate_tokens_rough(text)

    def exceeds_budget(self, tool_name: str, content: str) -> bool:
        """Return True if *content* exceeds the inline budget for *tool_name*."""
        if not self.enabled:
            return False
        max_tokens = self.max_tokens_for_tool(tool_name)
        if max_tokens == float("inf"):
            return False
        return self.estimate_tokens(content) > max_tokens

    def within_budget(self, tool_name: str, content: str) -> bool:
        """Return True if *content* is within the inline budget for *tool_name*."""
        return not self.exceeds_budget(tool_name, content)


@dataclass
class TruncationResult:
    """Result of applying a tool-output budget to a result string."""

    content: str
    """The (possibly truncated/externalized) content safe for inline context."""
    truncated: bool
    """True if the original content was modified."""
    original_tokens: int
    """Token estimate of the original unmodified content."""
    retained_tokens: int
    """Token estimate of the returned content."""
    budget_tokens: int
    """The budget that was applied."""
    artifact_id: Optional[str] = None
    """If externalized, the artifact ID for retrieval."""


def apply_output_budget(
    tool_name: str,
    content: str,
    budget: ToolOutputBudget,
    artifact_store=None,
    session_id: Optional[str] = None,
    namespace: str = "default",
) -> TruncationResult:
    """Apply the tool-output budget to a single tool result.

    If the content exceeds the budget, it is either:
    * Externalized to the artifact store (if an artifact_store and session_id
      are provided), returning a reference placeholder; or
    * Truncated inline with a truncation indicator.

    Exit codes, errors, structured fields, result counts, warnings and
    truncation indicators are preserved in the returned content.
    """
    original_tokens = budget.estimate_tokens(content)
    max_tokens = budget.max_tokens_for_tool(tool_name)

    if max_tokens == float("inf") or original_tokens <= max_tokens:
        return TruncationResult(
            content=content,
            truncated=False,
            original_tokens=original_tokens,
            retained_tokens=original_tokens,
            budget_tokens=int(max_tokens) if max_tokens != float("inf") else 0,
        )

    # Content exceeds budget — try externalization first.
    if artifact_store is not None and session_id is not None:
        try:
            artifact_id = artifact_store.store(
                session_id=session_id,
                namespace=namespace,
                tool_name=tool_name,
                content=content,
            )
            preview_chars = max_tokens * 4  # rough char equivalent of budget
            preview = content[:preview_chars]
            if len(content) > preview_chars:
                preview += "\n...[truncated]..."
            externalized = (
                f'<artifact-ref id="{artifact_id}" tool="{tool_name}">\n'
                f"The full tool result ({original_tokens:,} est. tokens) exceeds the "
                f"inline budget ({max_tokens:,} tokens) and was externalized.\n"
                f"Retrieve it via the artifact store (artifact id: {artifact_id}).\n"
                f"Preview:\n{preview}\n"
                f"</artifact-ref>"
            )
            return TruncationResult(
                content=externalized,
                truncated=True,
                original_tokens=original_tokens,
                retained_tokens=budget.estimate_tokens(externalized),
                budget_tokens=max_tokens,
                artifact_id=artifact_id,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Artifact store failed for %s, falling back to truncation: %s", tool_name, exc)

    # Fallback: inline truncation with indicator.
    preview_chars = max_tokens * 4
    preview = content[:preview_chars]
    truncated_content = (
        f"{preview}\n\n"
        f"[Truncated: tool response was {original_tokens:,} est. tokens, "
        f"inline budget is {max_tokens:,} tokens. "
        f"Full output not available in context.]"
    )
    return TruncationResult(
        content=truncated_content,
        truncated=True,
        original_tokens=original_tokens,
        retained_tokens=budget.estimate_tokens(truncated_content),
        budget_tokens=max_tokens,
    )


def load_budget_from_config(config: Optional[dict]) -> ToolOutputBudget:
    """Build a ToolOutputBudget from a hermes config dict.

    Reads ``compression.tool_output.*`` keys:
      - enabled (bool)
      - default_max_tokens (int)
      - budgets.<category> (int per category)
    """
    if not config:
        return ToolOutputBudget(enabled=False)

    tool_output_cfg = config.get("compression", {}).get("tool_output", {})
    if not isinstance(tool_output_cfg, dict):
        return ToolOutputBudget(enabled=False)

    enabled = tool_output_cfg.get("enabled", False)
    default_max_tokens = int(tool_output_cfg.get("default_max_tokens", 2_000))
    budgets = dict(DEFAULT_OUTPUT_BUDGETS)
    cfg_budgets = tool_output_cfg.get("budgets", {})
    if isinstance(cfg_budgets, dict):
        for cat, val in cfg_budgets.items():
            try:
                budgets[cat] = int(val)
            except (TypeError, ValueError):
                logger.warning("Invalid tool_output budget for %s: %r", cat, val)

    tool_categories = dict(DEFAULT_TOOL_CATEGORIES)
    cfg_categories = tool_output_cfg.get("tool_categories", {})
    if isinstance(cfg_categories, dict):
        tool_categories.update(cfg_categories)

    return ToolOutputBudget(
        enabled=bool(enabled),
        default_max_tokens=default_max_tokens,
        budgets=budgets,
        tool_categories=tool_categories,
    )
