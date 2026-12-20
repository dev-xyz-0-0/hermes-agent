# P0.9 staging and production checklist

## Before deployment

- [ ] Use an isolated staging profile, a disposable session and synthetic history. Confirm each configured provider is approved to receive the summary input.
- [ ] Verify secret availability through the provider's credential store without printing tokens. Check model access and endpoint compatibility separately for every account, including Grok OAuth and DeepSeek.
- [ ] Prefer the registered endpoint. Pair a nonstandard endpoint with its own credentials. Confirm the selected model has room for the summary prompt and requested output.
- [ ] Record the last known good release and preserve configuration for rollback.

## Authorized staging only

- [ ] Confirm a normal primary summary commits once. Check context usage on the next request.
- [ ] Simulate a denied primary using a controlled test transport. Check that DeepSeek receives the configured model through its own authentication route. Verify the final rebuilt request is below 108,000 tokens for the incident budget.
- [ ] Repeat with each configured fallback placed first. Verify the provider, model, transport and outcome in redacted diagnostics.
- [ ] Deny both attempts. Confirm no third inference route, failed fence and unchanged transcript. Recreate the agent for the same session and verify failed routes are skipped.
- [ ] Rotate a test credential or enable a new independent route. Verify immediate recovery and isolation from another session.
- [ ] Cancel a delayed attempt. Verify no late publication and no duplicated tool results.

## Rollout gate

- [ ] Proceed only after offline validation, authenticated staging checks and deployment approval. Monitor failure status by role, skipped candidates, cooldowns, compaction outcomes and post-compression budget checks.
- [ ] Stop rollout for unexpected credential destinations, excess attempts, damaged transcripts or invalid budget commits. Restore the previous release and configuration under the deployment procedure. No data migration is required.
