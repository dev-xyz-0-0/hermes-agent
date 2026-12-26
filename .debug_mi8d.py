"""Trace plan_candidate internals inside apply_migration."""

import os
import tempfile
from pathlib import Path

home = Path(tempfile.mkdtemp()) / "hermes_home"
(home / "memories").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)

import plugins.memory.holographic.consolidation as cons_mod  # noqa: E402
from plugins.memory.holographic.migration import (  # noqa: E402
    MigrationOperation,
    MigrationPlan,
    apply_migration,
)
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402

orig_plan = cons_mod.plan_candidate


def traced_plan(candidate, existing_facts, *, fuzzy_enabled=True, fuzzy_ngram_threshold=None):
    print(
        "TRACE plan_candidate op=%r scope=%r old_text=%r content=%r existing=%d"
        % (candidate.operation, candidate.scope, candidate.old_text, candidate.content, len(existing_facts or []))
    )
    for r in existing_facts or []:
        print("   existing row:", r.get("fact_id"), r.get("content"))
    res = orig_plan(candidate, existing_facts, fuzzy_enabled=fuzzy_enabled, fuzzy_ngram_threshold=fuzzy_ngram_threshold)
    print("TRACE plan_candidate -> action=%r reason=%r" % (res.action, res.reason))
    return res


cons_mod.plan_candidate = traced_plan

tmp = Path(tempfile.mkdtemp())
store = MemoryStore(db_path=tmp / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)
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
plan = MigrationPlan(operations=[op], namespace=ns, dry_run=False)
res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=False)
print("RESULT applied=%r skipped=%r failures=%r" % (res.applied, res.skipped, res.failures))
print("final:", [(r[0], r[1]) for r in store._conn.execute("SELECT content, status FROM facts ORDER BY content")])
store.close()
