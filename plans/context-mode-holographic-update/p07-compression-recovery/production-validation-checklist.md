# P0.7 production validation checklist

## Before rollout

- [ ] Review [offline results](test-results.md) including the rerun of the nine baseline failures.
- [ ] Confirm the deployed revision, rollback artifact and approval for any live traffic or gateway restart.
- [ ] Verify the primary summary route and one approved fallback with an independent available endpoint and credentials. Check that the backup permits the data classification and expected input size. Do not log keys or transcript content.
- [ ] Confirm the intended Grok cap and compression thresholds remain unchanged.

## Controlled validation after approval

- [ ] Use synthetic turns and an isolated session. For the reference case verify 121,416 estimated input tokens, 120,000 cap and 108,000 recovery target.
- [ ] Induce a safe primary failure in a controlled environment. Verify one classified warning with no sensitive values and at most two logical attempts. Confirm the backup was used once.
- [ ] On success verify one committed summary, intact tool pairs, no stale cooldown, and a rebuilt estimate below the target including every overhead bucket. Verify the actual outgoing request remains below the cap after final prompt preparation.
- [ ] With no usable fallback or an invalid fallback, verify zero commits, unchanged transcript and previous summary, failed terminal state, and no request during cooldown.
- [ ] Cancel during recovery and verify a late response cannot publish. Verify a context overflow consumes only the existing same-route retry.

## Stop and rollback

Stop rollout on exposed credentials, unexpected provider selection, repeated fallback, stale commits, transcript loss or oversized dispatch. Preserve redacted diagnostics, revert to the approved prior artifact, and confirm session continuity. No live validation or deployment was performed during offline implementation.
