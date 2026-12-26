"""Patch plugins/memory/holographic/migration.py:
1. Phase-1 call site: `operations` -> `executable` in _apply_holographic_writes call.
2. Phase-2 call site: `operations` -> `executable` in _apply_injected_file_changes call.
Run with .venv/bin/python from the repo root.
"""

from pathlib import Path

path = Path("plugins/memory/holographic/migration.py")
text = path.read_text(encoding="utf-8")

patches = [
    (
        "            retriever,\n            operations,\n            plan.namespace,",
        "            retriever,\n            executable,\n            plan.namespace,",
    ),
    (
        "        injected_writes, file_failures = _apply_injected_file_changes(operations)",
        "        injected_writes, file_failures = _apply_injected_file_changes(executable)",
    ),
]

count = 0
for old, new in patches:
    if old not in text:
        raise SystemExit(f"PATCH FAILED: not found:\n{old!r}")
    text = text.replace(old, new, 1)
    count += 1

path.write_text(text, encoding="utf-8")
print(f"patched {count} sites in {path}")
