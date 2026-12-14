# C v1.3A — Live Smoke Observations

**Class:** operator observation + source-backed investigation  
**Incident window:** 2026-12-14 ~16:08–16:11 SGT (08:08–08:11 UTC)  
**Repo HEAD at investigation:** `ed622d79d33845a01df1160a7de20a04c7dbdb38` (`main`, C v1.2 merged)

## Deployment baseline (local workstation)

| Item | Finding | Class |
|---|---|---|
| Local git | Clean plans already committed in `ed622d79` | VERIFIED |
| Local gateway process | **Not running hermes-gateway** here | VERIFIED |
| Local `gateway_state.json` | Feishu lock error; state `starting`; not Telegram smoke host | VERIFIED |
| Local sessions | Stale 2026-12-11 JSON only — **no Dec 14 TG transcripts** | VERIFIED |
| Live host | Remote `hermes-vm` via gcloud SSH (IAP) observed in process list | INFERRED operator target |
| Deployed revision on VM | **Not inspected without live SSH/agent tools this phase** | INSUFFICIENT local evidence |

Local `journalctl --user -u hermes-gateway.service` was not viable (service not active locally). Remote logs were **not** pulled to avoid unapproved live network/ops scope beyond read-only local filesystem.

## Live UX symptoms (operator report)

| Test | Observation |
|---|---|
| 1 | Complete explanation; live 💭 fragments short/broken (“The”) |
| 2 | Preparing/started/completed tools OK; full architecture report delivered |
| 3 | Long multi-message report; stopped mid-list with **cursor still visible** `2. ▉` |
| Follow-up “continue ?” | Also incomplete, ending with **cursor** `… such ▉` |

## Evidence gaps

1. No access here to remote VM gateway logs for 08:08–08:11 UTC.  
2. No Dec 14 session JSON/SQLite rows on this machine for bot transcript comparison.  
3. Provider finish_reason / usage for the turn **not** available locally.

## What can still be concluded

Cursor persistence after turn end is **not expected** by design:

- Clean `_DONE` path strips cursor (`stream_consumer.py` display_text omits cursor when `got_done`).  
- Seeing `▉` after the turn implies the clean final path did **not** complete while an intermediate cursor draft had already been sent.

That alone is strong source evidence of a **finalization defect**, independent of remote logs.
