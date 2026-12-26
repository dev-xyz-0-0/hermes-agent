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
text = "I use PostgreSQL for analytics."
store.add_fact(text, namespace=ns)
(tmp / "memories" / "MEMORY.md").write_text(ENTRY_DELIMITER.join([text]))
op = MigrationOperation(
    operation="forget",
    source="MEMORY.md",
    target="memory",
    injected_content="",
    holographic_content=text,
    old_text=text,
    reason="forget",
    estimated_chars_saved=len(text),
    file_hash=None,
)
plan = MigrationPlan(operations=[op], namespace=ns, dry_run=False)
res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
print(
    "applied=%r skipped=%r failures=%r hw=%r iw=%r" % (res.applied, res.skipped, res.failures, res.holographic_writes, res.injected_writes)
)
rows = [(r[0], r[1]) for r in store._conn.execute("SELECT content, status FROM facts ORDER BY content")]
print("rows:", rows)
print("file:", repr((tmp / "memories" / "MEMORY.md").read_text()))
store.close()
