"""Reproduce test_mi_8 exactly, with debug output."""

import os
import tempfile
from pathlib import Path

home = Path(tempfile.mkdtemp()) / "hermes_home"
(home / "memories").mkdir(parents=True)
os.environ["HERMES_HOME"] = str(home)

from plugins.memory.holographic.migration import (
    MigrationOperation,
    MigrationPlan,
    apply_migration,
)
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore
from tools.memory_tool import ENTRY_DELIMITER

tmp = Path(os.environ["HERMES_HOME"])
store = MemoryStore(db_path=Path(tempfile.mkdtemp()) / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)
(tmp / "memories" / "MEMORY.md").write_text(ENTRY_DELIMITER.join([old_text]))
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
res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
print(
    "applied:", res.applied, "skipped:", res.skipped, "failures:", res.failures, "hw:", res.holographic_writes, "iw:", res.injected_writes
)
rows = [(r[0], r[1]) for r in store._conn.execute("SELECT content, status FROM facts WHERE namespace=? ORDER BY content", (ns,))]
print("rows:", rows)
print("file:", repr((tmp / "memories" / "MEMORY.md").read_text()))
store.close()
