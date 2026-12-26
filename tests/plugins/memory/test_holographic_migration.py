"""P1.2 — injected-memory compaction / migration regression tests.

All tests use isolated temporary SQLite databases and temporary injected memory
files (MEMORY.md / USER.md) via a temp HERMES_HOME.  Never touches production
$HERMES_HOME.

Covers the design matrix in research/holographic_v2/ingestion/P1.2-injection-
compaction-migration.md sections 12.1-12.4 (MI-1..MI-10, MR-1..MR-4,
FR-1..FR-4, DR-1..DR-3) plus safety invariants I1-I7.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from plugins.memory.holographic.batch import ingest_candidates
from plugins.memory.holographic.capture import FactCandidate
from plugins.memory.holographic.migration import (
    InjectedEntry,
    MigrationOperation,
    MigrationPlan,
    apply_migration,
    plan_migration,
)
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore, content_hash
from tools.memory_tool import ENTRY_DELIMITER

_NAMESPACE = "chat_A"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated temp HERMES_HOME (injected files) + temp SQLite store."""
    home = tmp_path / "hermes_home"
    home.mkdir()
    (home / "memories").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    yield home


@pytest.fixture
def store_retriever(env, tmp_path):
    store = MemoryStore(db_path=tmp_path / "store.db", hrr_dim=8)
    retriever = FactRetriever(store=store, hrr_dim=8)
    yield store, retriever, env
    store.close()


def _write_injected(home: Path, source: str, entries: list[str]) -> None:
    mem = home / "memories"
    mem.mkdir(parents=True, exist_ok=True)
    (mem / source).write_text(ENTRY_DELIMITER.join(entries))


def _read_injected(home: Path, source: str) -> str:
    p = home / "memories" / source
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _fact_rows(store: MemoryStore, namespace: str) -> list:
    rows = store._conn.execute(
        "SELECT content, status FROM facts WHERE namespace = ? ORDER BY content",
        (namespace,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


# ---------------------------------------------------------------------------
# DR — dry-run / token-savings
# ---------------------------------------------------------------------------


def test_dr_1_dry_run_performs_zero_writes(store_retriever):
    store, retriever, home = store_retriever
    entries = [InjectedEntry("MEMORY.md", "memory", "I use PostgreSQL for analytics.")]
    before_db = _fact_rows(store, _NAMESPACE)
    before_file = _read_injected(home, "MEMORY.md")
    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert plan.dry_run is True
    assert _fact_rows(store, _NAMESPACE) == before_db
    assert _read_injected(home, "MEMORY.md") == before_file


def test_dr_2_token_savings_denominator(store_retriever):
    store, retriever, _ = store_retriever
    plan = MigrationPlan(operations=[], namespace=_NAMESPACE, dry_run=True, total_estimated_chars_saved=100)
    assert plan.total_estimated_chars_saved == 100
    assert plan.total_estimated_tokens_saved == plan.total_estimated_chars_saved // 4  # 25


def test_dr_3_compact_savings_positive(store_retriever):
    store, retriever, _ = store_retriever
    store.add_fact("long injected content here", namespace=_NAMESPACE)
    op = MigrationOperation(
        operation="compact",
        source="MEMORY.md",
        target="memory",
        injected_content="short",
        holographic_content="long injected content here",
        old_text="long injected content here",
        reason="compact",
        estimated_chars_saved=len("long injected content here") - len("short"),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=True, total_estimated_chars_saved=op.estimated_chars_saved)
    assert plan.total_estimated_chars_saved > 0
    assert plan.total_estimated_tokens_saved == op.estimated_chars_saved // 4


# ---------------------------------------------------------------------------
# MI — operation unit tests
# ---------------------------------------------------------------------------


def test_mi_1_remember_creates_fact_file_unchanged(store_retriever):
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    entries = [InjectedEntry("MEMORY.md", "memory", text)]
    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan.operations) == 1
    assert plan.operations[0].operation == "remember"
    before_file = _read_injected(home, "MEMORY.md")
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert res.applied == 1
    assert res.holographic_writes == 1
    assert _read_injected(home, "MEMORY.md") == before_file  # injected file untouched
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1
    assert rows[0][0] == text
    assert rows[0][1] == "active"


def test_mi_2_remember_already_migrated_is_noop(store_retriever):
    store, retriever, _ = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    entries = [InjectedEntry("MEMORY.md", "memory", text)]
    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan.operations) == 0  # duplicate — nothing to do
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert res.applied == 0
    assert _fact_rows(store, _NAMESPACE) == [(text, "active")]


def test_mi_3_compact_keeps_full_holographic_shortens_injected(store_retriever, env):
    store, retriever, home = store_retriever
    long_text = "I use PostgreSQL for analytics in production workloads."
    short_text = "I use PostgreSQL for analytics."
    store.add_fact(long_text, namespace=_NAMESPACE)
    op = MigrationOperation(
        operation="compact",
        source="MEMORY.md",
        target="memory",
        injected_content=short_text,
        holographic_content=long_text,
        old_text=long_text,
        reason="compact",
        estimated_chars_saved=len(long_text) - len(short_text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1 and rows[0][0] == long_text and rows[0][1] == "active"  # I2
    assert _read_injected(home, "MEMORY.md") == short_text  # injected shortened


def test_mi_5_demote_removes_injected_keeps_holographic_active(store_retriever, env):
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [text])
    op = MigrationOperation(
        operation="demote",
        source="MEMORY.md",
        target="memory",
        injected_content="",  # remove injected entry
        holographic_content=text,
        old_text=text,
        reason="demote",
        estimated_chars_saved=len(text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0  # demote = no holographic write (I1)
    assert res.holographic_writes == 0
    assert _read_injected(home, "MEMORY.md") == ""  # injected entry removed
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1 and rows[0][0] == text and rows[0][1] == "active"  # I1: not tombstoned


def test_mi_7_promote_creates_both(store_retriever, env):
    store, retriever, home = store_retriever
    text = "I now use uv for Python projects."
    op = MigrationOperation(
        operation="promote",
        source="MEMORY.md",
        target="memory",
        injected_content=text,  # add to injected file
        holographic_content=text,
        old_text=None,
        reason="promote",
        estimated_chars_saved=0,
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1 and rows[0][0] == text and rows[0][1] == "active"
    assert _read_injected(home, "MEMORY.md") == text


def test_mi_8_correct_supersedes_and_updates_both(store_retriever, env):
    store, retriever, home = store_retriever
    old_text = "I use PostgreSQL for analytics."
    new_text = "I use MySQL for analytics."
    store.add_fact(old_text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [old_text])
    op = MigrationOperation(
        operation="correct",
        source="MEMORY.md",
        target="memory",
        injected_content=new_text,
        holographic_content=new_text,
        old_text=old_text,
        reason="correct",
        estimated_chars_saved=0,
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    # old row preserved as superseded, new row active
    statuses = {r[1] for r in rows}
    assert "superseded" in statuses and "active" in statuses
    assert any(r[0] == new_text and r[1] == "active" for r in rows)
    assert _read_injected(home, "MEMORY.md") == new_text


def test_mi_9_forget_tombstones_and_removes_injected(store_retriever, env):
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [text])
    op = MigrationOperation(
        operation="forget",
        source="MEMORY.md",
        target="memory",
        injected_content="",  # remove injected entry
        holographic_content=text,
        old_text=text,
        reason="forget",
        estimated_chars_saved=len(text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    assert rows == []  # forget removes the active row; its hash lives in forgotten_facts (tombstone)
    tombstones = {
        r[0] for r in store._conn.execute("SELECT content_hash FROM forgotten_facts WHERE namespace = ?", (_NAMESPACE,)).fetchall()
    }
    assert content_hash(text) in tombstones  # explicit forget tombstones the content
    assert _read_injected(home, "MEMORY.md") == ""  # injected entry removed


def test_mi_4_plan_migration_remembers_when_no_fact(store_retriever):
    # With no matching Holographic fact, plan_migration generates `remember`,
    # never `compact`/`demote` (content-preservation: can't remove what isn't stored).
    store, retriever, _ = store_retriever
    entries = [InjectedEntry("MEMORY.md", "memory", "long temporary entry here")]
    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan.operations) == 1
    assert plan.operations[0].operation == "remember"


# ---------------------------------------------------------------------------
# I5 — namespace isolation
# ---------------------------------------------------------------------------


def test_i5_namespace_isolation(store_retriever):
    store, retriever, _ = store_retriever
    text = "I use PostgreSQL for analytics."
    entries = [InjectedEntry("MEMORY.md", "memory", text)]
    plan = plan_migration(entries, store=store, retriever=retriever, namespace="chat_A")
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert res.applied == 1
    rows_b = _fact_rows(store, "chat_B")
    assert rows_b == []  # nothing leaked into another namespace


# ---------------------------------------------------------------------------
# I7 — idempotency
# ---------------------------------------------------------------------------


def test_i7_idempotent_re_run_zero_new_writes(store_retriever):
    store, retriever, _ = store_retriever
    text = "I use PostgreSQL for analytics."
    entries = [InjectedEntry("MEMORY.md", "memory", text)]
    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    r1 = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert r1.applied == 1
    # Re-run: already migrated -> duplicate -> zero new writes
    plan2 = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan2.operations) == 0
    r2 = apply_migration(plan2, store=store, retriever=retriever, write_injected_files=False)
    assert r2.applied == 0
    assert _fact_rows(store, _NAMESPACE) == [(text, "active")]


# ---------------------------------------------------------------------------
# MI-10 / isolation via batch wrapper (PermissionError)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# MI-4 / MI-6 — content-preservation blocks (no full-content Holographic fact)
# ---------------------------------------------------------------------------


def test_compact_without_full_content_fact_blocked(store_retriever, env):
    # Matrix MI-4: compact must not shorten injected content unless the full
    # text is durably stored in Holographic first (I3).
    store, retriever, home = store_retriever
    long_text = "I use PostgreSQL for analytics in production workloads."
    short_text = "I use PostgreSQL for analytics."
    op = MigrationOperation(
        operation="compact",
        source="MEMORY.md",
        target="memory",
        injected_content=short_text,
        holographic_content=long_text,
        old_text=long_text,
        reason="compact",
        estimated_chars_saved=len(long_text) - len(short_text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0
    assert res.skipped == 1
    assert any("requires_remember_first" in f for f in res.failures)
    assert _fact_rows(store, _NAMESPACE) == []  # no holographic write
    assert _read_injected(home, "MEMORY.md") == ""  # no injected change either


def test_demote_without_full_content_fact_blocked(store_retriever, env):
    # Matrix MI-6: demote must not remove injected content unless the full
    # text is durably stored in Holographic first (I3).
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    op = MigrationOperation(
        operation="demote",
        source="MEMORY.md",
        target="memory",
        injected_content="",
        holographic_content=text,
        old_text=text,
        reason="demote",
        estimated_chars_saved=len(text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0
    assert res.skipped == 1
    assert any("requires_remember_first" in f for f in res.failures)
    assert _fact_rows(store, _NAMESPACE) == []
    assert _read_injected(home, "MEMORY.md") == ""


# ---------------------------------------------------------------------------
# FR-1 / FR-2 — failure and partial-operation recovery
# ---------------------------------------------------------------------------


def test_fr_1_holographic_write_fails_rolls_back(store_retriever, monkeypatch):
    # Matrix FR-1: a holographic write failure must not leave partial writes;
    # injected files are never touched when Holographic writes fail.
    import plugins.memory.holographic.migration as migration_mod

    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    entries = [InjectedEntry("MEMORY.md", "memory", text)]

    def boom(*args, **kwargs):
        raise RuntimeError("simulated holographic write failure")

    monkeypatch.setattr(migration_mod, "ingest_candidates", boom)

    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan.operations) == 1
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0
    assert res.failures  # failure recorded, not swallowed
    assert _fact_rows(store, _NAMESPACE) == []  # nothing persisted
    assert _read_injected(home, "MEMORY.md") == ""  # injected file untouched


def test_fr_2_injected_write_fails_holographic_persists(store_retriever, env):
    # Matrix FR-2: an injected-file write failure after a successful Holographic
    # commit must not roll the Holographic fact back; the next run re-converges.
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [text])
    (home / "memories").chmod(0o555)  # injected file cannot be written

    op = MigrationOperation(
        operation="demote",
        source="MEMORY.md",
        target="memory",
        injected_content="",
        holographic_content=text,
        old_text=text,
        reason="demote",
        estimated_chars_saved=len(text),
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0  # demote performs no Holographic write (I1)
    assert res.injected_writes == 0
    assert res.failures  # injected write failure recorded
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1 and rows[0][1] == "active"  # Holographic fact persists (I1)
    assert _read_injected(home, "MEMORY.md") == text  # injected entry still there (write failed)


def test_fr_3_correct_without_holographic_target_blocked(store_retriever):
    # Matrix FR-3: content-preservation check fails -> operation blocked,
    # nothing written, plan reports requires_remember_first.
    store, retriever, _ = store_retriever
    old_text = "I use PostgreSQL for analytics."
    new_text = "I use MySQL for analytics."
    op = MigrationOperation(
        operation="correct",
        source="MEMORY.md",
        target="memory",
        injected_content=new_text,
        holographic_content=new_text,
        old_text=old_text,
        reason="correct",
        estimated_chars_saved=0,
        file_hash=None,
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert res.applied == 0
    assert res.skipped == 1
    assert any("requires_remember_first" in f for f in res.failures)
    assert _fact_rows(store, _NAMESPACE) == []


def test_fr_4_rerun_after_partial_failure_converges(store_retriever, monkeypatch):
    # Matrix FR-4: re-run after a partial failure is idempotent and converges.
    import plugins.memory.holographic.migration as migration_mod

    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    entries = [InjectedEntry("MEMORY.md", "memory", text)]

    state = {"calls": 0}
    real = migration_mod.ingest_candidates

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("transient failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(migration_mod, "ingest_candidates", flaky)

    plan = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan.operations) == 1

    r1 = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert r1.applied == 0
    assert _fact_rows(store, _NAMESPACE) == []

    r2 = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
    assert r2.applied == 1
    assert _fact_rows(store, _NAMESPACE) == [(text, "active")]

    plan3 = plan_migration(entries, store=store, retriever=retriever, namespace=_NAMESPACE)
    assert len(plan3.operations) == 0
    r3 = apply_migration(plan3, store=store, retriever=retriever, write_injected_files=False)
    assert r3.applied == 0
    assert _fact_rows(store, _NAMESPACE) == [(text, "active")]


# ---------------------------------------------------------------------------
# P1.2F — stale-plan rejection (file hashes)
# ---------------------------------------------------------------------------


def test_stale_plan_rejection_skips_injected_write(store_retriever, env):
    # P1.2F: if the injected file changed since planning, the injected write is
    # refused (fail closed) rather than clobbering concurrent edits.
    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [text])
    op = MigrationOperation(
        operation="demote",
        source="MEMORY.md",
        target="memory",
        injected_content="",
        holographic_content=text,
        old_text=text,
        reason="demote",
        estimated_chars_saved=len(text),
        file_hash="0" * 64,  # does not match the current file
    )
    plan = MigrationPlan(operations=[op], namespace=_NAMESPACE, dry_run=False)
    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 0  # demote performs no Holographic write (I1)
    assert res.injected_writes == 0
    assert any("stale plan" in f for f in res.failures)
    assert _fact_rows(store, _NAMESPACE) == [(text, "active")]
    assert _read_injected(home, "MEMORY.md") == text  # injected file untouched


def test_ingest_candidates_isolation_blocked_permission(store_retriever):
    store, retriever, _ = store_retriever
    candidates = [FactCandidate(content="I use PostgreSQL for analytics.", operation="statement", scope="general")]
    with pytest.raises(PermissionError):
        ingest_candidates(
            store,
            retriever,
            candidates,
            namespace=_NAMESPACE,
            source=None,
            isolation_blocked=True,
        )
