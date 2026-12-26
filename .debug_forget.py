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
text = "I use PostgreSQL for analytics."
store.add_fact(text, namespace=ns)
cand = FactCandidate(content=text, operation="forget", scope="", old_text=text)
existing = c._search_existing(retriever, cand, ns)
print("existing:", [(r["fact_id"], r["content"]) for r in existing])
plan = c.plan_candidate(cand, existing)
print("plan:", plan.action, plan.reason)

# Now via ingest_candidates (as batch does)
from plugins.memory.holographic.batch import SourceContext, ingest_candidates

res = ingest_candidates(
    store,
    retriever,
    [FactCandidate(content=text, operation="forget", scope="", old_text=text)],
    namespace=ns,
    source=SourceContext(via="t", extraction_method="t", confidence=1.0, source_type="t"),
    category="general",
)
print("batch statuses:", [(i.status, i.reason) for i in res.items])
rows = [(r[0], r[1]) for r in store._conn.execute("SELECT content, status FROM facts")]
print("rows:", rows)
store.close()
