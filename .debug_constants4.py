import tempfile
from pathlib import Path

import plugins.memory.holographic.consolidation as c
from plugins.memory.holographic.capture import FactCandidate
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore

orig_plan = c.plan_candidate


def traced_plan(candidate, existing_facts, *, fuzzy_enabled=True, fuzzy_ngram_threshold=None):
    print(
        "TRACE ENTRY op=%r scope=%r old_text=%r content=%r id=%r"
        % (candidate.operation, candidate.scope, candidate.old_text, candidate.content, id(candidate))
    )
    return orig_plan(candidate, existing_facts, fuzzy_enabled=fuzzy_enabled, fuzzy_ngram_threshold=fuzzy_ngram_threshold)


c.plan_candidate = traced_plan

tmp = Path(tempfile.mkdtemp())
store = MemoryStore(db_path=tmp / "s.db", hrr_dim=8)
retriever = FactRetriever(store=store, hrr_dim=8)
ns = "chat_A"
old_text = "I use PostgreSQL for analytics."
new_text = "I use MySQL for analytics."
store.add_fact(old_text, namespace=ns)
cand = FactCandidate(content=new_text, operation="correct", scope="", old_text=old_text)
print("cand.operation before:", cand.operation, id(cand))
existing = c._search_existing(retriever, cand, ns)
plan = c.plan_candidate(cand, existing)
print("plan:", plan.action, plan.reason)
store.close()
