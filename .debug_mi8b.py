"""Instrument supersede_fact inside apply_migration."""

import os
import tempfile
from pathlib import Path

home = Path(tempfile.mkdtemp()) / "hermes_home"
(home / "memories").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)

import sqlite3  # noqa: E402

from plugins.memory.holographic.migration import (  # noqa: E402
    MigrationOperation,
    MigrationPlan,
    apply_migration,
)
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402
from tools.memory_tool import ENTRY_DELIMITER  # noqa: E402

orig_supersede = MemoryStore.supersede_fact


def traced(self, old_fact_id, new_content, *args, **kwargs):
    before = list(self._conn.execute("SELECT fact_id, content, status FROM facts ORDER BY fact_id"))
    print(
        "TRACE supersede_fact called: old_id=%r new=%r txn_depth=%r in_transaction=%r"
        % (old_fact_id, new_content, getattr(self, "_txn_depth", None), self._conn.in_transaction)
    )
    print("TRACE before:", [(r[0], r[1], r[2]) for r in before])
    try:
        result = orig_supersede(self, old_fact_id, new_content, *args, **kwargs)
    except Exception as e:
        print("TRACE supersede_fact RAISED:", e)
        raise
    after = list(self._conn.execute("SELECT fact_id, content, status FROM facts ORDER BY fact_id"))
    print("TRACE after:", [(r[0], r[1], r[2]) for r in after], "-> returned", result)
    return result


MemoryStore.supersede_fact = traced

tmp = Path(tempfile.mkdtemp())
store = MemoryStore(db_path=tmp / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)
print("after add_fact:", [(r[0], r[1]) for r in store._conn.execute("SELECT content, status FROM facts")])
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
