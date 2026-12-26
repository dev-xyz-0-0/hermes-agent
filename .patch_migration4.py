"""Import STATUS_FORGOTTEN in migration.py."""

from pathlib import Path

path = Path("plugins/memory/holographic/migration.py")
text = path.read_text(encoding="utf-8")

old = "    STATUS_DUPLICATE,\n    STATUS_INSERTED,\n    STATUS_SUPERSEDED,\n"
new = "    STATUS_DUPLICATE,\n    STATUS_FORGOTTEN,\n    STATUS_INSERTED,\n    STATUS_SUPERSEDED,\n"

if old not in text:
    raise SystemExit("PATCH FAILED: import block not found")
text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")
print("patched imports")
