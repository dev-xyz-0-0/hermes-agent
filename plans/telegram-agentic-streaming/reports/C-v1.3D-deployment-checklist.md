# C v1.3D — Deployment Checklist

**Do not execute automatically.** Operator-owned.

## Pre-deploy

- [ ] Review diff: `run_agent.py`, `gateway/run.py`, `gateway/stream_consumer.py`  
- [ ] Confirm offline evidence: 13 cont + 383 + 2391 gw + 281 recovery + 1226 run_agent  
- [ ] Backup config: `cp ~/.hermes/config.yaml ~/.hermes/config.yaml.bak.$(date +%Y%m%d%H%M%S)` (or profile path)  
- [ ] Tag/commit on release branch  

## Deploy

- [ ] Ship code to smoke/production host  
- [ ] Restart gateway process  
- [ ] Confirm process up; Telegram connected  

## Live smoke (minimum)

1. **Short stop** — complete answer, no sticky cursor  
2. **Long write (force length if possible)** — auto-continue; single coherent answer; no “please continue” needed  
3. **Multi-tool then long answer** — tools once; final complete; no sticky `▉`  
4. **Cancel mid-run** — stops cleanly; next message works  
5. **Reasoning on (optional)** — 💭 optional; final still clean  

## Rollback

1. Revert the three production files (or previous tag)  
2. Restart gateway  
3. Restore config only if operator changed it  

## Abort criteria

- Sticky cursor on completed turns  
- Silent mid-answer cut with no continue and no notice  
- Tools re-execute on length continue  
- New gateway crash loops  

## Sign-off

| Role | Result | Date |
|---|---|---|
| Operator | PASS / FAIL | |
