# Handover — C v1.3D

## Status

Offline validation of **C v1.3B + C v1.3C** complete.

**Decision: CONDITIONAL GO** (see `reports/C-v1.3D-release-readiness.md`).

## Uncommitted production

| File | Fix |
|---|---|
| `gateway/stream_consumer.py` | stream_completed / cancel cursor |
| `gateway/run.py` | already_sent gate; 30s stream wait |
| `run_agent.py` | multi-mode length continue; Codex content extract for length |

## Key offline numbers

- 13 continuation-focused  
- 383 agent/stream  
- **2391** gateway  
- 281 recovery/compression  
- **1226** run_agent+acp  

## Extra bug fixed in D

Codex `max_output_tokens` was falsely treated as thinking exhaustion (`_trunc_content is None`). Now extracts text via normalize before that check.

## Operator next

1. Commit  
2. Deploy + restart  
3. Follow `reports/C-v1.3D-deployment-checklist.md` live smoke  

## Do not without approval

Live API, gateway restart, commit/push from agent session.
