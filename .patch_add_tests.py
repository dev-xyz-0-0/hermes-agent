"""Append missing matrix tests (MI-4/MI-6 blocks, FR-1..FR-4, stale-plan) to the migration test file."""

from pathlib import Path

path = Path("tests/plugins/memory/test_holographic_migration.py")
text = path.read_text(encoding="utf-8")

anchor = "def test_ingest_candidates_isolation_blocked_permission"
if anchor not in text:
    raise SystemExit("PATCH FAILED: anchor not found")

addition = """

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

"""

text = text.replace(anchor, addition + "\n" + anchor, 1)
path.write_text(text, encoding="utf-8")
print("appended", addition.count("def test"), "new tests")
