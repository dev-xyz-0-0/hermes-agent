"""Fix operation names in migration.py:
'correct' -> 'correction', 'forget' -> 'forget' to match FactCandidate contract
and consolidation.plan_candidate expectations.
"""

from pathlib import Path

path = Path("plugins/memory/holographic/migration.py")
text = path.read_text(encoding="utf-8")

old = """            candidate = FactCandidate(
                content=content,
                operation=op.operation,
                scope="",
                old_text=op.old_text or content,
            )"""
new = """            candidate = FactCandidate(
                content=content,
                # FactCandidate.operation is "statement" | "correction" | "forget"
                # (see capture.py) and consolidation.plan_candidate keys off it.
                operation="correction" if op.operation == "correct" else "forget",
                scope="",
                old_text=op.old_text or content,
            )"""

if old not in text:
    raise SystemExit("PATCH FAILED: target block not found")
text = text.replace(old, new, 1)
path.write_text(text, encoding="utf-8")
print("patched operation mapping")
