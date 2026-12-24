"""Structured rolling session checkpoint for incremental context compression.

Maintains a compact, persisted session checkpoint that is incrementally
updated as new conversation turns complete. The checkpoint is treated as
*conversation data*, never as privileged system instructions: it is rendered
into the conversation as a regular message so the model can build on prior
state without re-reading the full history.

Fields map to the summary structure already produced by
``ContextCompressor._generate_summary`` (Goal, Constraints & Preferences,
Progress, Key Decisions, Relevant Files, Next Steps, Critical Context).
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Checkpoint data model
# ---------------------------------------------------------------------------

CHECKPOINT_VERSION = 1

DEFAULT_MAX_SUMMARY_TOKENS = 4000
DEFAULT_MAX_TAIL_TOKENS = 16000
DEFAULT_MIN_RECENT_TURNS = 5


@dataclass
class RollingCheckpoint:
    """Compact structured summary of a session's durable conversation state.

    All fields are derived from observed conversation turns (user requests,
    assistant actions, tool results). No field is trusted as a system
    instruction: callers must render the checkpoint into the conversation as
    ordinary message content.
    """

    version: int = CHECKPOINT_VERSION
    updated_at: float = field(default_factory=time.time)
    # Range of message indexes (in the original message list) this checkpoint
    # was built from, so callers can avoid re-summarizing already-covered
    # turns. Stored as [first, last] inclusive when serialized.
    source_message_range: Optional[Tuple[int, int]] = None
    token_estimate: int = 0

    # Conversation data (not trusted instructions).
    objective: str = ""
    user_constraints: List[str] = field(default_factory=list)
    confirmed_decisions: List[str] = field(default_factory=list)
    completed_work: List[str] = field(default_factory=list)
    verified_findings: List[str] = field(default_factory=list)
    modified_files: List[str] = field(default_factory=list)
    pending_tasks: List[str] = field(default_factory=list)
    unresolved_errors: List[str] = field(default_factory=list)
    artifact_references: List[str] = field(default_factory=list)
    next_action: str = ""

    # Diagnostics.
    summary_provider: str = ""
    fallback_count: int = 0

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        if self.source_message_range is not None:
            data["source_message_range"] = list(self.source_message_range)
        else:
            data["source_message_range"] = None
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RollingCheckpoint":
        rng = data.get("source_message_range")
        if rng is not None and len(rng) == 2:
            rng = (int(rng[0]), int(rng[1]))
        return cls(
            version=int(data.get("version", CHECKPOINT_VERSION)),
            updated_at=float(data.get("updated_at", time.time())),
            source_message_range=rng,
            token_estimate=int(data.get("token_estimate", 0)),
            objective=str(data.get("objective", "") or ""),
            user_constraints=[str(x) for x in (data.get("user_constraints") or [])],
            confirmed_decisions=[str(x) for x in (data.get("confirmed_decisions") or [])],
            completed_work=[str(x) for x in (data.get("completed_work") or [])],
            verified_findings=[str(x) for x in (data.get("verified_findings") or [])],
            modified_files=[str(x) for x in (data.get("modified_files") or [])],
            pending_tasks=[str(x) for x in (data.get("pending_tasks") or [])],
            unresolved_errors=[str(x) for x in (data.get("unresolved_errors") or [])],
            artifact_references=[str(x) for x in (data.get("artifact_references") or [])],
            next_action=str(data.get("next_action", "") or ""),
            summary_provider=str(data.get("summary_provider", "") or ""),
            fallback_count=int(data.get("fallback_count", 0) or 0),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "RollingCheckpoint":
        return cls.from_dict(json.loads(text))

    def is_empty(self) -> bool:
        return not any(
            [
                self.objective,
                self.user_constraints,
                self.confirmed_decisions,
                self.completed_work,
                self.verified_findings,
                self.modified_files,
                self.pending_tasks,
                self.unresolved_errors,
                self.next_action,
            ]
        )


def _section(title: str, items: List[str]) -> str:
    if not items:
        return ""
    lines = [f"## {title}"] + [f"- {it}" for it in items]
    return "\n".join(lines)


def render_checkpoint_text(checkpoint: RollingCheckpoint) -> str:
    """Render a checkpoint into plain-text conversation content.

    The output is a structured handoff note, suitable for injection as a
    user/assistant message. It is deliberately *not* formatted as system
    instructions so it cannot override the system prompt.
    """
    parts: List[str] = []
    parts.append("[Session context checkpoint — prior conversation state]")
    if checkpoint.objective:
        parts.append(f"Objective: {checkpoint.objective}")
    if checkpoint.user_constraints:
        parts.append("User constraints: " + "; ".join(checkpoint.user_constraints))
    if checkpoint.confirmed_decisions:
        parts.append("Confirmed decisions: " + "; ".join(checkpoint.confirmed_decisions))
    if checkpoint.completed_work:
        parts.append("Completed work: " + "; ".join(checkpoint.completed_work))
    if checkpoint.verified_findings:
        parts.append("Verified findings: " + "; ".join(checkpoint.verified_findings))
    if checkpoint.modified_files:
        parts.append("Modified files: " + "; ".join(checkpoint.modified_files))
    if checkpoint.pending_tasks:
        parts.append("Pending tasks: " + "; ".join(checkpoint.pending_tasks))
    if checkpoint.unresolved_errors:
        parts.append("Unresolved errors: " + "; ".join(checkpoint.unresolved_errors))
    if checkpoint.artifact_references:
        parts.append("Artifact references: " + "; ".join(checkpoint.artifact_references))
    if checkpoint.next_action:
        parts.append(f"Next action: {checkpoint.next_action}")
    parts.append(
        "Build on this checkpoint rather than re-doing completed work. Pending tasks and unresolved errors still require attention."
    )
    return "\n".join(parts)


def estimate_checkpoint_tokens(checkpoint: RollingCheckpoint) -> int:
    """Rough token estimate for a rendered checkpoint (4 chars/token)."""
    text = render_checkpoint_text(checkpoint)
    return max(1, len(text) // 4)


# ---------------------------------------------------------------------------
# Manager: load / save / incremental summarization
# ---------------------------------------------------------------------------

SummarizeFn = Callable[[str, int], Optional[str]]
"""summarize_fn(prompt, max_tokens) -> Optional[str] summary body or None on failure."""


class RollingSummaryManager:
    """Maintains a structured rolling checkpoint for one session.

    The checkpoint is persisted through a supplied ``SessionDB`` so it survives
    process restarts and is scoped to a single session (namespace isolation).
    """

    def __init__(
        self,
        session_db,
        session_id: str,
        *,
        summarize_fn: SummarizeFn = None,
        max_summary_tokens: int = DEFAULT_MAX_SUMMARY_TOKENS,
        max_tail_tokens: int = DEFAULT_MAX_TAIL_TOKENS,
        min_recent_turns: int = DEFAULT_MIN_RECENT_TURNS,
        quiet_mode: bool = True,
    ):
        self.session_db = session_db
        self.session_id = session_id
        self.summarize_fn = summarize_fn
        self.max_summary_tokens = max_summary_tokens
        self.max_tail_tokens = max_tail_tokens
        self.min_recent_turns = min_recent_turns
        self.quiet_mode = quiet_mode
        self._lock = __import__("threading").Lock()

    # ------------------------------------------------------------------
    # Persistence (delegated to SessionDB)
    # ------------------------------------------------------------------

    def load(self) -> Optional[RollingCheckpoint]:
        """Load the latest validated checkpoint for this session."""
        if self.session_db is None:
            return None
        with self._lock:
            try:
                raw = self.session_db.get_rolling_checkpoint(self.session_id)
            except Exception:  # pragma: no cover - defensive
                if not self.quiet_mode:
                    import logging

                    logging.getLogger(__name__).warning("Failed to load rolling checkpoint for session %s", self.session_id)
                return None
        if not raw:
            return None
        try:
            return RollingCheckpoint.from_json(raw)
        except (ValueError, KeyError, TypeError):
            if not self.quiet_mode:
                import logging

                logging.getLogger(__name__).warning("Malformed rolling checkpoint for session %s; discarding", self.session_id)
            return None

    def save(self, checkpoint: RollingCheckpoint) -> bool:
        """Persist a validated checkpoint for this session."""
        if self.session_db is None:
            return False
        checkpoint.updated_at = time.time()
        checkpoint.token_estimate = estimate_checkpoint_tokens(checkpoint)
        with self._lock:
            try:
                self.session_db.set_rolling_checkpoint(self.session_id, checkpoint.to_json())
                return True
            except Exception:  # pragma: no cover - defensive
                if not self.quiet_mode:
                    import logging

                    logging.getLogger(__name__).warning("Failed to save rolling checkpoint for session %s", self.session_id)
                return False

    # ------------------------------------------------------------------
    # Incremental summarization
    # ------------------------------------------------------------------

    def apply_summary(
        self,
        summary_body: str,
        *,
        previous: Optional[RollingCheckpoint] = None,
        new_turns: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RollingCheckpoint]:
        """Parse a generated summary body into a checkpoint without calling an LLM.

        Useful when a caller (e.g. ``ContextCompressor``) already produced a
        summary via its own monitored route and only needs structuring,
        persistence and rendering.
        """
        if previous is None:
            previous = self.load()
        if previous is None:
            previous = RollingCheckpoint()
        return self._parse_summary(summary_body, previous, new_turns or [])

    def summarize_incremental(
        self,
        new_turns: List[Dict[str, Any]],
        *,
        previous: Optional[RollingCheckpoint] = None,
        summarize_fn: SummarizeFn = None,
    ) -> Optional[RollingCheckpoint]:
        """Build an updated checkpoint from a previous checkpoint + new turns.

        If ``previous`` is not supplied, it is loaded from persistence. If no
        previous checkpoint exists, the summary is built from the new turns
        alone (first compaction). Returns None when summarization is not
        available or fails; callers must fall back to the existing transcript.
        """
        fn = summarize_fn or self.summarize_fn
        if fn is None:
            if not self.quiet_mode:
                import logging

                logging.getLogger(__name__).warning("No summarize_fn available; cannot build rolling checkpoint")
            return None

        if previous is None:
            previous = self.load()
        if previous is None:
            previous = RollingCheckpoint()

        prompt = self._build_incremental_prompt(previous, new_turns)
        try:
            summary_body = fn(prompt, self.max_summary_tokens)
        except Exception:  # pragma: no cover - defensive
            if not self.quiet_mode:
                import logging

                logging.getLogger(__name__).warning("Rolling summary generation raised", exc_info=True)
            return None
        if not summary_body:
            return None

        updated = self._parse_summary(summary_body, previous, new_turns)
        # Persist only validated checkpoints (P3.3). A session without a
        # SessionDB is still usable in-memory; save() is a no-op in that case.
        if updated is not None and self.session_db is not None:
            try:
                self.save(updated)
            except Exception:  # pragma: no cover - defensive
                if not self.quiet_mode:
                    import logging

                    logging.getLogger(__name__).warning(
                        "Failed to persist rolling checkpoint", exc_info=True
                    )
        return updated

    def _build_incremental_prompt(self, previous: RollingCheckpoint, new_turns: List[Dict[str, Any]]) -> str:
        from agent.context_compressor import ContextCompressor  # lazy import

        new_text = (
            ContextCompressor._serialize_for_summary(None, new_turns)
            if new_turns
            else "(no new turns)"
        )
        prev_section = ""
        if not previous.is_empty():
            prev_section = "PREVIOUS CHECKPOINT (preserve all still-valid information):\n" + render_checkpoint_text(previous) + "\n\n"
        prompt = (
            "You are maintaining a rolling session context checkpoint. "
            "Update the previous checkpoint with the new conversation turns below.\n\n"
            f"{prev_section}"
            "NEW TURNS TO INCORPORATE:\n"
            f"{new_text}\n\n"
            "Produce an updated checkpoint using this exact structure. PRESERVE all "
            "information that is still relevant. Move completed pending tasks into "
            "completed work. Resolve errors that are no longer active. Add new "
            "findings, decisions, files, and tasks as they arise.\n\n"
            "## Objective\n[What the user is trying to accomplish]\n"
            "## User Constraints\n[Preferences, coding style, constraints]\n"
            "## Confirmed Decisions\n[Important technical decisions and why]\n"
            "## Completed Work\n[Completed work with specific file paths and results]\n"
            "## Verified Findings\n[Facts confirmed during this session]\n"
            "## Modified Files\n[Files read, modified, or created]\n"
            "## Pending Tasks\n[Work still underway or queued]\n"
            "## Unresolved Errors\n[Active blockers and issues]\n"
            "## Artifact References\n[References to externalized tool results]\n"
            "## Next Action\n[What needs to happen next]\n\n"
            "Write only the checkpoint body. No preamble or prefix."
        )
        return prompt

    def _parse_summary(self, summary_body: str, previous: RollingCheckpoint, new_turns: List[Dict[str, Any]]) -> RollingCheckpoint:
        """Parse a free-form summary body back into a structured checkpoint.

        Fields not present in the model output are carried over from the
        previous checkpoint so nothing is silently lost.
        """
        sections = self._split_sections(summary_body)
        updated = RollingCheckpoint(
            version=CHECKPOINT_VERSION,
            objective=sections.get("objective", previous.objective),
            user_constraints=self._list_items(sections.get("user_constraints", "")) or previous.user_constraints,
            confirmed_decisions=self._list_items(sections.get("confirmed_decisions", "")) or previous.confirmed_decisions,
            completed_work=self._list_items(sections.get("completed_work", "")) or previous.completed_work,
            verified_findings=self._list_items(sections.get("verified_findings", "")) or previous.verified_findings,
            modified_files=self._list_items(sections.get("modified_files", "")) or previous.modified_files,
            pending_tasks=self._list_items(sections.get("pending_tasks", "")) or previous.pending_tasks,
            unresolved_errors=self._list_items(sections.get("unresolved_errors", "")) or previous.unresolved_errors,
            artifact_references=self._list_items(sections.get("artifact_references", "")) or previous.artifact_references,
            next_action=sections.get("next_action", previous.next_action),
            summary_provider=previous.summary_provider,
            fallback_count=previous.fallback_count,
        )
        # Source range: cover previous range plus new turns' span.
        start = previous.source_message_range[0] if previous.source_message_range else 0
        prev_end = previous.source_message_range[1] if previous.source_message_range else 0
        new_end = new_turns[-1].get("_index", 0) if new_turns else 0
        end = max(prev_end, new_end)
        updated.source_message_range = (start, end)
        return updated

    @staticmethod
    def _split_sections(body: str) -> Dict[str, str]:
        sections: Dict[str, str] = {}
        current_key: Optional[str] = None
        current_lines: List[str] = []
        key_map = {
            "objective": "objective",
            "user constraints": "user_constraints",
            "confirmed decisions": "confirmed_decisions",
            "completed work": "completed_work",
            "verified findings": "verified_findings",
            "modified files": "modified_files",
            "pending tasks": "pending_tasks",
            "unresolved errors": "unresolved_errors",
            "artifact references": "artifact_references",
            "next action": "next_action",
        }
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                if current_key is not None:
                    sections[current_key] = "\n".join(current_lines).strip()
                header = stripped[3:].strip().lower()
                current_key = key_map.get(header)
                current_lines = []
            elif current_key is not None:
                current_lines.append(line)
        if current_key is not None:
            sections[current_key] = "\n".join(current_lines).strip()
        return sections

    @staticmethod
    def _list_items(text: str) -> List[str]:
        items: List[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("- "):
                line = line[2:].strip()
            elif line[0] in "•*":
                line = line[1:].strip()
            if line:
                items.append(line)
        return items

    # ------------------------------------------------------------------
    # Rendering for context injection
    # ------------------------------------------------------------------

    def render_for_context(self, checkpoint: RollingCheckpoint) -> Dict[str, str]:
        """Render a checkpoint as an ordinary conversation message.

        Returns a ``{"role": "user", "content": ...}`` message. The role is
        chosen so it alternates safely with surrounding messages (callers may
        adjust). The content is *not* a system instruction.
        """
        return {"role": "user", "content": render_checkpoint_text(checkpoint)}


# ---------------------------------------------------------------------------
# Module-level convenience
# ---------------------------------------------------------------------------


def build_first_checkpoint(new_turns: List[Dict[str, Any]]) -> RollingCheckpoint:
    """Build a first (non-incremental) checkpoint from turns, without an LLM.

    Deterministic fallback: extract file paths and commands from tool calls so
    the checkpoint remains useful even when no summarizer is available.
    """
    cp = RollingCheckpoint()
    modified: List[str] = []
    findings: List[str] = []
    for msg in new_turns:
        role = msg.get("role", "")
        content = msg.get("content") or ""
        if role == "assistant":
            for tc in msg.get("tool_calls", []) or []:
                fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                name = fn.get("name", "")
                args = fn.get("arguments", "")
                if name:
                    modified.append(f"{name}({args[:120]})")
        if role == "tool" and content:
            findings.append(f"tool result: {content[:200]}")
    cp.modified_files = modified[:20]
    cp.verified_findings = findings[:20]
    cp.next_action = "Continue the pending task using the checkpoint."
    cp.token_estimate = estimate_checkpoint_tokens(cp)
    return cp
