import tempfile
from pathlib import Path

import plugins.memory.holographic.consolidation as c
from plugins.memory.holographic.capture import FactCandidate
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore

orig_rank = c._rank_matches


def traced_rank(rows, compare_text, scope):
    res = orig_rank(rows, compare_text, scope)
    print(
        "TRACE _rank_matches compare=%r scope=%r -> best=%r score=%r tied=%r"
        % (compare_text, scope, None if res[0] is None else res[0].get("fact_id"), res[1], res[2])
    )
    return res


c._rank_matches = traced_rank

tmp = Path(tempfile.mkdtemp())
store = MemoryStore(db_path=tmp / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)
cand = FactCandidate(content=new_text, operation="correct", scope="", old_text=old_text)
existing = c._search_existing(retriever, cand, ns)
plan = c.plan_candidate(cand, existing)
print("plan:", plan.action, plan.reason)
store.close()
