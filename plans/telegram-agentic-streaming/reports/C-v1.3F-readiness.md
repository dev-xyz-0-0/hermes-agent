# C v1.3F — Readiness

## Root cause classification (incident Test 3)

**PRIMARY (confirmed):** `FINALIZATION_RACE` + `STREAM_CONSUMER_TRUNCATED`

`already_sent` was true after intermediate cursor drafts; consumer `wait_for(5s)` could cancel before `_DONE` drained; gateway suppressed full `final_response`.

**SECONDARY (possible, unproven for live turn):** `PROVIDER_OUTPUT_TRUNCATED` for content length.

**Cursor `▉` sticky:** confirms non-clean stream finalization (not expected model text).

## Minimal corrective changes (implemented, uncommitted)

| File | Change |
|---|---|
| `gateway/stream_consumer.py` | `stream_completed` flag; cancel strip-cursor; only set completed on `_DONE` path |
| `gateway/run.py` | already_sent requires `stream_completed`; timeout 5→30s + warning |
| `tests/gateway/test_stream_consumer.py` | finalization regression tests |

## Reasoning / progress observations (non-blocking for this defect)

- Fragmented 💭 (“The”) is throttle+tail design (120-char last line), not finalization bug.  
- Preparing/running/completed volume is C v1 UX, separate.  
- Live vs post-hoc duplication known C v1.1 limitation.  
- No evidence of encrypted/restricted reasoning exposure in source path (text deltas only).

## Decision: **CONDITIONAL GO** for C v1.3 finalization patch

| Criterion | Status |
|---|---|
| Root cause source-confirmed | Pass |
| Minimal fix + tests | Pass (26 + 129) |
| Live log/session proof of this specific turn | Missing (remote) |
| Full gateway re-run after patch | Recommended before deploy |
| Duplicate full final after partial stream | Acceptable residual |

**NO-GO** for further UX work (progress consolidation, compaction visibility) until this patch is deployed and smoke Test 3–style long answers verified.

## Stop

No commit/push/gateway restart. Awaiting approval to commit fix and re-deploy.
