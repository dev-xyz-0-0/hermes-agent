"""Count STATUS_FORGOTTEN as an applied holographic write in migration.py."""

from pathlib import Path

path = Path("plugins/memory/holographic/migration.py")
text = path.read_text(encoding="utf-8")

old = """        if item.status == STATUS_INSERTED:
            applied += 1
            holographic_writes += 1
        elif item.status == STATUS_SUPERSEDED:
            applied += 1
            holographic_writes += 1
        elif item.status == STATUS_DUPLICATE:
            skipped += 1
        else:
            skipped += 1"""
new = """        if item.status in {STATUS_INSERTED, STATUS_SUPERSEDED, STATUS_FORGOTTEN}:
            applied += 1
            holographic_writes += 1
        elif item.status == STATUS_DUPLICATE:
            skipped += 1
        else:
            skipped += 1"""

if old not in text:
    raise SystemExit("PATCH FAILED: target block not found")
text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")
print("patched STATUS_FORGOTTEN counting")
