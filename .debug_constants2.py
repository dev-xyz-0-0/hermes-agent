import tempfile
from pathlib import Path

import plugins.memory.holographic.consolidation as c
from plugins.memory.holographic.capture import FactCandidate
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore

tmp = Path(tempfile.mkdtemp())
store = MemoryStore(db_path=tmp / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)

cand = FactCandidate(content=new_text, operation="correct", scope="", old_text=old_text)
existing = c._search_existing(retriever, cand, ns)
print("existing:", [(r["fact_id"], r["content"]) for r in existing])

# Call the correction-branch logic manually:
scope = cand.scope or "user"
compare = f"{c._scope_text(scope)} {cand.old_text}".strip()
print("compare:", repr(compare))
best, score, tied = c._rank_matches(existing, compare, scope)
print("best:", None if best is None else best["fact_id"], "score:", score, "tied:", tied)
print("_scope_compatible('', row):", c._scope_compatible("", existing[0]))

plan = c.plan_candidate(cand, existing)
print("plan:", plan.action, plan.reason)
store.close()
