"""Trace which code path produces STATUS_SUPERSEDED inside apply_migration."""

import os
import tempfile
from pathlib import Path

home = Path(tempfile.mkdtemp()) / "hermes_home"
(home / "memories").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)

import plugins.memory.holographic.batch as batch_mod  # noqa: E402
from plugins.memory.holographic.batch import SourceContext  # noqa: E402
from plugins.memory.holographic.migration import (  # noqa: E402
    MigrationOperation,
    MigrationPlan,
    apply_migration,
)
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402

orig_plan = batch_mod._plan_and_apply


def traced_plan(store, retriever, candidate, *, namespace, category, source, fuzzy_enabled, fuzzy_ngram_threshold, dry_run, idx):
    print(
        "TRACE _plan_and_apply idx=%r op=%r scope=%r old_text=%r content=%r"
        % (idx, candidate.operation, candidate.scope, candidate.old_text, candidate.content)
    )
    res = orig_plan(
        store,
        retriever,
        candidate,
        namespace=namespace,
        category=category,
        source=source,
        fuzzy_enabled=fuzzy_enabled,
        fuzzy_ngram_threshold=fuzzy_ngram_threshold,
        dry_run=dry_run,
        idx=idx,
    )
    print("TRACE _plan_and_apply -> status=%r reason=%r fact_id=%r related=%r" % (res.status, res.reason, res.fact_id, res.related_id))
    return res


batch_mod._plan_and_apply = traced_plan

orig_super = MemoryStore.supersede_fact


def traced_super(self, old_fact_id, new_content, *args, **kwargs):
    print("TRACE supersede_fact old=%r new=%r depth=%r" % (old_fact_id, new_content, getattr(self, "_txn_depth", None)))
    return orig_super(self, old_fact_id, new_content, *args, **kwargs)


MemoryStore.supersede_fact = traced_super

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
