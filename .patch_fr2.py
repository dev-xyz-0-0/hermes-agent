"""FR-2: create the injected file before chmodding the directory."""

from pathlib import Path

path = Path("tests/plugins/memory/test_holographic_migration.py")
text = path.read_text(encoding="utf-8")

old = """    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    (home / "memories").chmod(0o555)  # injected file cannot be written"""
new = """    store, retriever, home = store_retriever
    text = "I use PostgreSQL for analytics."
    store.add_fact(text, namespace=_NAMESPACE)
    _write_injected(home, "MEMORY.md", [text])
    (home / "memories").chmod(0o555)  # injected file cannot be written"""

if old not in text:
    raise SystemExit("PATCH FAILED: FR-2 block not found")
text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")
print("patched FR-2")
