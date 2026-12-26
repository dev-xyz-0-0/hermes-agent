"""Update test_mi_9 assertion to match codebase-consistent forget behavior."""

from pathlib import Path

path = Path("tests/plugins/memory/test_holographic_migration.py")
text = path.read_text(encoding="utf-8")

old = """    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    assert len(rows) == 1 and rows[0][1] == "forgotten"  # only explicit forget tombstones
    assert _read_injected(home, "MEMORY.md") == ""  # injected entry removed"""
new = """    res = apply_migration(plan, store=store, retriever=retriever, write_injected_files=True)
    assert res.applied == 1
    rows = _fact_rows(store, _NAMESPACE)
    assert rows == []  # forget removes the active row; its hash lives in forgotten_facts (tombstone)
    tombstones = store._conn.execute(
        "SELECT content_hash FROM forgotten_facts WHERE namespace = ?", (_NAMESPACE,)
    ).fetchall()
    assert (content_hash(text),) in tombstones  # explicit forget tombstones the content
    assert _read_injected(home, "MEMORY.md") == ""  # injected entry removed"""

if old not in text:
    raise SystemExit("PATCH FAILED: target block not found")
text = text.replace(old, new, 1)

# content_hash is imported at module level already? add import if missing.
if "from plugins.memory.holographic.store import content_hash" not in text:
    text = text.replace(
        "from plugins.memory.holographic.store import MemoryStore",
        "from plugins.memory.holographic.store import MemoryStore, content_hash",
    )

path.write_text(text, encoding="utf-8")
print("patched test_mi_9")
