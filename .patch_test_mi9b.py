"""Compare tombstone hashes as scalars (sqlite3.Row != tuple)."""

from pathlib import Path

path = Path("tests/plugins/memory/test_holographic_migration.py")
text = path.read_text(encoding="utf-8")

old = """    tombstones = store._conn.execute(
        "SELECT content_hash FROM forgotten_facts WHERE namespace = ?", (_NAMESPACE,)
    ).fetchall()
    assert (content_hash(text),) in tombstones  # explicit forget tombstones the content"""
new = """    tombstones = {r[0] for r in store._conn.execute(
        "SELECT content_hash FROM forgotten_facts WHERE namespace = ?", (_NAMESPACE,)
    ).fetchall()}
    assert content_hash(text) in tombstones  # explicit forget tombstones the content"""

if old not in text:
    raise SystemExit("PATCH FAILED: tombstone block not found")
text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")
print("patched tombstone assertion")
