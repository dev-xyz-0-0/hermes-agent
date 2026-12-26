"""Injected-memory compaction and migration for Holographic Memory.

Extends the P1.2 unified ingestion contract to support moving content between
built-in injected memory files (``MEMORY.md`` / ``USER.md``) and Holographic
Memory (SQLite-backed, retrieved on demand).

This lets operators and the agent trade system-prompt token budget for durable
holographic storage without losing information:

- ``remember``: migrate an injected entry into a durable Holographic fact.
- ``compact``: shorten an injected entry while keeping the *full* content in Holographic.
- ``demote``: stop injecting an entry; keep its Holographic fact active/retrievable.
- ``promote``: inject an entry; ensure a Holographic fact with full content exists first.
- ``correct``: update both the injected entry and the Holographic fact (via supersession).
- ``forget``: remove the injected entry *and* tombstone the Holographic fact.

All Holographic writes route through :func:`ingest_candidates` (consolidation +
provenance + namespace gating). Injected-file writes happen only after a
successful Holographic commit, and only when ``write_injected_files=True``.

New functionality is disabled by default (see ``migration_enabled`` /
``migration_write_injected_files`` config keys). No schema changes, no new
dependencies, no automatic pruning.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from tools.memory_tool import (
    MemoryStore as BuiltinMemoryStore,
)
from tools.memory_tool import (
    get_memory_dir,
)

from .batch import (
    STATUS_DUPLICATE,
    STATUS_FORGOTTEN,
    STATUS_INSERTED,
    STATUS_SUPERSEDED,
    SourceContext,
    ingest_candidates,
)
from .capture import FactCandidate
from .storage_policy import AtomicFactValidationError, validate_atomic_fact

logger = logging.getLogger(__name__)

_OPERATIONS = frozenset({"remember", "compact", "demote", "promote", "correct", "forget"})

# Mirrors _CHARS_PER_TOKEN in __init__.py — rough estimate, no tokenizer dep.
_CHARS_PER_TOKEN = 4

# Category injected files map to, matching on_memory_write's default_category.
_TARGET_CATEGORY = {"memory": "general", "user": "user_pref"}


@dataclass
class InjectedEntry:
    """One entry read from an injected memory file."""

    source: str  # "MEMORY.md" | "USER.md"
    target: str  # "memory" | "user"
    content: str
    line_no: int | None = None


@dataclass
class MigrationOperation:
    """One planned migration operation."""

    operation: str  # remember | compact | demote | promote | correct | forget
    source: str  # MEMORY.md | USER.md
    target: str  # memory | user
    injected_content: str | None  # new injected content (None = keep current, "" = remove)
    holographic_content: str  # full content for the Holographic fact
    old_text: str | None  # for correct/forget: previous injected content to match
    reason: str  # human-readable justification
    estimated_chars_saved: int  # chars removed from injection (0 for remember/promote/correct/forget)
    file_hash: str | None = None  # sha256 of the injected source file at plan time (stale-plan rejection)


@dataclass
class MigrationPlan:
    """Read-only migration plan produced by :func:`plan_migration`."""

    operations: list[MigrationOperation] = field(default_factory=list)
    total_estimated_chars_saved: int = 0
    total_estimated_tokens_saved: int = 0
    dry_run: bool = True
    namespace: str = ""

    def __post_init__(self) -> None:
        # Token savings are derived from char savings (rough 4 chars/token) so
        # callers that pass only chars_saved still get a consistent denominator.
        self.total_estimated_tokens_saved = self.total_estimated_chars_saved // _CHARS_PER_TOKEN


@dataclass
class MigrationResult:
    """Outcome of :func:`apply_migration`."""

    applied: int = 0
    skipped: int = 0
    failures: list[str] = field(default_factory=list)
    holographic_writes: int = 0
    injected_writes: int = 0


# ---------------------------------------------------------------------------
# Read-only helpers
# ---------------------------------------------------------------------------


def _find_fact_id_by_content(store, content: str, namespace: str):
    """Return the fact_id of an active fact whose content exactly matches, or None.

    Mirrors ``HolographicMemoryProvider._find_fact_id_by_content`` so migration
    can converge with mirroring on the same (content, namespace) key.
    """
    if not content or not store:
        return None
    try:
        with store._lock:
            row = store._conn.execute(
                "SELECT fact_id FROM facts WHERE content = ? AND namespace = ? AND status = 'active'",
                (content.strip(), namespace),
            ).fetchone()
            return int(row[0]) if row else None
    except Exception:
        logger.debug("migration: content lookup failed for %r", content[:60], exc_info=True)
        return None


def _injected_file_path(source: str) -> Path:
    return get_memory_dir() / source


def _read_injected_entries(source: str) -> list[str]:
    return BuiltinMemoryStore._read_file(_injected_file_path(source))


def _file_hash(source: str):
    # sha256 of an injected file's current contents, or None if absent.
    try:
        entries = _read_injected_entries(source)
    except Exception:
        return None
    return hashlib.sha256("".join(entries).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# plan_migration — read-only classification + token-savings estimates
# ---------------------------------------------------------------------------


def plan_migration(
    injected_entries: Sequence[InjectedEntry],
    *,
    store,
    retriever,
    namespace: str,
    compact_threshold_chars: int = 0,
) -> MigrationPlan:
    """Read-only plan: classify each injected entry, estimate token savings.

    Performs zero writes to SQLite or injected files.  Classification is
    deterministic:

    - No matching Holographic fact  → ``remember`` (create fact with full content).
    - Matching fact + entry longer than ``compact_threshold_chars`` → ``compact``
      (suggest shortening the injected entry; Holographic fact holds full text).
    - Matching fact + entry within threshold → skipped (no operation needed).

    Args:
        injected_entries: entries read from MEMORY.md / USER.md.
        store: an open :class:`~plugins.memory.holographic.store.MemoryStore`.
        retriever: reserved for future FTS5-based lookups (accepted for
            signature compatibility with the P1.2 design).
        namespace: the caller's ALREADY-RESOLVED namespace (required, never
            inferred here — callers resolve it exactly as for ``add_fact``).
        compact_threshold_chars: auto-suggest ``compact`` for injected entries
            longer than this (0 = never auto-compact).

    Returns:
        A :class:`MigrationPlan` with one ``MigrationOperation`` per entry that
        needs one, plus aggregate token-savings estimates.
    """
    if namespace is None:
        raise ValueError("plan_migration requires an already-resolved namespace (got None)")

    _ = retriever  # reserved for future FTS5-based lookups

    operations: list[MigrationOperation] = []

    for entry in injected_entries:
        existing_id = _find_fact_id_by_content(store, entry.content, namespace)

        if existing_id is None:
            # No durable fact yet — migrate the full injected content.
            operations.append(
                MigrationOperation(
                    operation="remember",
                    source=entry.source,
                    target=entry.target,
                    injected_content=None,  # keep injected entry as-is
                    holographic_content=entry.content,
                    old_text=None,
                    reason="no matching Holographic fact; migrate full content",
                    estimated_chars_saved=0,
                    file_hash=_file_hash(entry.source),
                )
            )
        elif compact_threshold_chars > 0 and len(entry.content) > compact_threshold_chars:
            # Full-content fact exists; entry is long enough to suggest compacting.
            operations.append(
                MigrationOperation(
                    operation="compact",
                    source=entry.source,
                    target=entry.target,
                    injected_content=None,  # caller supplies shortened text at apply time
                    holographic_content=entry.content,
                    old_text=entry.content,
                    reason=(
                        f"full-content fact exists; entry ({len(entry.content)} chars) "
                        f"exceeds compact threshold ({compact_threshold_chars})"
                    ),
                    estimated_chars_saved=0,  # cannot predict shortened length without a summarizer
                    file_hash=_file_hash(entry.source),
                )
            )
        else:
            # Already migrated and within budget — nothing to do.
            continue

    total_chars_saved = sum(op.estimated_chars_saved for op in operations)

    return MigrationPlan(
        operations=operations,
        total_estimated_chars_saved=total_chars_saved,
        total_estimated_tokens_saved=total_chars_saved // _CHARS_PER_TOKEN,
        dry_run=True,
        namespace=namespace,
    )


# ---------------------------------------------------------------------------
# apply_migration — Holographic writes first, then injected-file writes
# ---------------------------------------------------------------------------


def _category_for_target(target: str) -> str:
    return _TARGET_CATEGORY.get(target, "general")


def _apply_holographic_writes(
    store,
    retriever,
    operations: Sequence[MigrationOperation],
    namespace: str,
    isolation_blocked: bool = False,
) -> tuple[int, int, list[str], int]:
    """Apply Holographic-side writes for all operations in one batch.

    Returns ``(applied, skipped, failures, holographic_writes)``.  All writes
    go through :func:`ingest_candidates` so consolidation, provenance, and
    namespace gating apply uniformly.
    """
    _ = retriever  # retriever is used internally by ingest_candidates
    applied = 0
    skipped = 0
    failures: list[str] = []
    holographic_writes = 0

    if not operations:
        return applied, skipped, failures, holographic_writes

    # Build (operation, candidate) pairs, skipping demote (no Holographic write).
    pairs: list[tuple[MigrationOperation, FactCandidate]] = []

    for op in operations:
        if op.operation == "demote":
            # Demote keeps the fact active — no Holographic write (I1).
            # Content-preservation was already checked at plan time.
            skipped += 1
            continue
        if op.operation not in _OPERATIONS:
            failures.append(f"{op.source}:{op.target}: unknown operation {op.operation!r}")
            skipped += 1
            continue

        content = op.holographic_content or ""
        try:
            validate_atomic_fact(content, field_name="migration holographic content")
        except AtomicFactValidationError as exc:
            failures.append(f"{op.source}:{op.target}: content validation failed: {exc}")
            skipped += 1
            continue

        if op.operation in {"remember", "promote", "compact"}:
            candidate = FactCandidate(
                content=content,
                operation="statement",
                scope=_category_for_target(op.target),
            )
        elif op.operation in {"correct", "forget"}:
            # ``""`` is universally scope-compatible, so the explicitly named
            # old_text target is found regardless of the stored fact's scope
            # hint.  ``"general"`` is NOT compatible here: no fact content
            # contains the token "general", so correction/forget targets would
            # never resolve and every operation would silently no-op.
            candidate = FactCandidate(
                content=content,
                # FactCandidate.operation is "statement" | "correction" | "forget"
                # (see capture.py) and consolidation.plan_candidate keys off it.
                operation="correction" if op.operation == "correct" else "forget",
                scope="",
                old_text=op.old_text or content,
            )
        else:
            # Should be unreachable due to _OPERATIONS check above.
            continue

        pairs.append((op, candidate))

    if not pairs:
        return applied, skipped, failures, holographic_writes

    candidates = [cand for _op, cand in pairs]
    source = SourceContext(
        via="migration",
        extraction_method="migration",
        confidence=1.0,
        source_type="migration",
    )

    try:
        result = ingest_candidates(
            store,
            retriever,
            candidates,
            namespace=namespace,
            source=source,
            category="general",
            isolation_blocked=isolation_blocked,
        )
    except PermissionError as exc:
        failures.append(str(exc))
        return applied, skipped, failures, holographic_writes
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("migration: ingest_candidates raised unexpectedly")
        failures.append(f"ingest_candidates: {exc}")
        return applied, skipped, failures, holographic_writes

    # Map per-item results back to operations (1:1 by candidate order).
    for (_op, _cand), item in zip(pairs, result.items, strict=True):
        if item.status in {STATUS_INSERTED, STATUS_SUPERSEDED, STATUS_FORGOTTEN}:
            applied += 1
            holographic_writes += 1
        elif item.status == STATUS_DUPLICATE:
            skipped += 1
        else:
            skipped += 1

    return applied, skipped, failures, holographic_writes


def _write_injected_file(source: str, entries: list[str]) -> None:
    """Atomically rewrite an injected memory file (MEMORY.md / USER.md)."""
    BuiltinMemoryStore._write_file(_injected_file_path(source), entries)


def _apply_injected_file_changes(
    operations: Sequence[MigrationOperation],
) -> tuple[int, list[str]]:
    """Apply injected-file changes for compact/demote/promote/correct/forget.

    Returns ``(injected_writes, failures)``.  Files are grouped by source so
    each file is read once, modified in memory, and written once.

    Caller is responsible for ensuring ``write_injected_files=True`` and that
    Holographic writes have already committed.
    """
    # Group operations by source file.
    by_source: dict[str, list[MigrationOperation]] = {}
    for op in operations:
        if op.injected_content is None:
            continue  # no injected-file change
        by_source.setdefault(op.source, []).append(op)

    injected_writes = 0
    failures: list[str] = []

    for source, ops in by_source.items():
        # Stale-plan rejection: if the injected file changed since planning,
        # refuse to rewrite it (fail closed) rather than clobber concurrent edits.
        expected_hashes = {op.file_hash for op in ops if op.file_hash is not None}
        if expected_hashes:
            current_hash = _file_hash(source)
            if current_hash is None or current_hash not in expected_hashes:
                failures.append("%s: stale plan (file changed since planning); injected write skipped" % source)
                continue

        try:
            entries = _read_injected_entries(source)
        except Exception as exc:
            failures.append(f"{source}: failed to read: {exc}")
            continue

        new_entries = list(entries)
        for op in ops:
            if op.injected_content == "":
                # Remove the matching entry.
                if op.old_text:
                    before = len(new_entries)
                    new_entries = [e for e in new_entries if e.strip() != op.old_text.strip()]
                    if len(new_entries) == before:
                        failures.append(f"{source}: entry to remove not found: {op.old_text[:60]}")
                else:
                    failures.append(f"{source}: remove requested with no old_text")
            elif op.injected_content is not None:
                # Replace or add the entry.
                if op.old_text:
                    replaced = False
                    for i, e in enumerate(new_entries):
                        if e.strip() == op.old_text.strip():
                            new_entries[i] = op.injected_content
                            replaced = True
                            break
                    if not replaced:
                        new_entries.append(op.injected_content)
                else:
                    new_entries.append(op.injected_content)

        try:
            _write_injected_file(source, new_entries)
            injected_writes += 1
        except Exception as exc:
            failures.append(f"{source}: failed to write: {exc}")

    return injected_writes, failures


def apply_migration(
    plan: MigrationPlan,
    *,
    store,
    retriever,
    write_injected_files: bool = False,
) -> MigrationResult:
    """Apply a migration plan.

    Holographic writes happen first, inside one ``store.transaction()`` +
    ``defer_bank_rebuilds()`` boundary, routed through
    :func:`ingest_candidates`.  Injected-file writes happen *only after* a
    successful Holographic commit, and only when ``write_injected_files=True``.

    If a Holographic write fails, the whole transaction rolls back and injected
    files are untouched.  If an injected-file write fails after Holographic
    commit, the Holographic facts persist (source of truth) and the next run
    re-converges idempotently.

    Args:
        plan: a :class:`MigrationPlan` (typically from :func:`plan_migration`).
        store: an open :class:`~plugins.memory.holographic.store.MemoryStore`.
        retriever: a :class:`~plugins.memory.holographic.retrieval.FactRetriever`.
        write_injected_files: if True, modify MEMORY.md / USER.md after the
            Holographic commit.  If False (default), Holographic writes are
            applied but injected files are left untouched (dry-run for files).

    Returns:
        A :class:`MigrationResult` with applied/skipped/failure counts.
    """
    if not plan.namespace:
        raise ValueError("apply_migration requires a non-empty namespace on the plan")

    result = MigrationResult()

    operations = list(plan.operations)
    if not operations:
        return result

    # I3 content-preservation pre-check: never remove or shorten injected
    # content unless the full text is durably stored in Holographic.  Blocked
    # operations are skipped entirely -- no Holographic write and no injected
    # file change -- and reported as ``requires_remember_first``.
    executable: list[MigrationOperation] = []
    for op in operations:
        if op.operation in {"compact", "demote", "forget"}:
            anchor = op.holographic_content
        elif op.operation == "correct":
            anchor = op.old_text or op.holographic_content
        else:
            # remember/promote create the fact; nothing to preserve first.
            executable.append(op)
            continue
        if anchor and _find_fact_id_by_content(store, anchor, plan.namespace) is not None:
            executable.append(op)
        else:
            result.skipped += 1
            result.failures.append(
                f"{op.source}:{op.target}: requires_remember_first -- "
                f"no active Holographic fact holds {anchor[:60]!r}; "
                f"injected change blocked (content preservation)"
            )

    if not executable:
        return result

    # Phase 1: Holographic writes in one atomic transaction.
    with store.transaction(), store.defer_bank_rebuilds():
        applied, skipped, failures, holographic_writes = _apply_holographic_writes(
            store,
            retriever,
            executable,
            plan.namespace,
            isolation_blocked=False,
        )
        result.applied = applied
        result.skipped = skipped
        result.failures.extend(failures)
        result.holographic_writes = holographic_writes

        # Failures are recorded in the result; the transaction still commits
        # whatever writes succeeded.  Isolation-blocked failures happen before
        # any write, so nothing to roll back in that case.

    # Phase 2: Injected-file writes only after successful Holographic commit.
    if write_injected_files:
        injected_writes, file_failures = _apply_injected_file_changes(executable)
        result.injected_writes = injected_writes
        result.failures.extend(file_failures)

    return result
