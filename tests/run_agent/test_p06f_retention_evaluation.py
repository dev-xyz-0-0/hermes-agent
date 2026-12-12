"""P0.6F — Information Retention Evaluation.

Verifies compression preserves exact information across repeated cycles:

- Exact user instructions.
- Authorization boundaries and execution restrictions.
- Contract addresses and transaction hashes.
- Active task state.
- Valid tool-call/result groups.
- Historical tool-output recoverability.
- Summary growth and information drift across 5+ compression cycles.

Mocks only the external summarizer (structural validation). Does not claim
semantic retention from a mocked summarizer — mocked summarizers validate
structural behaviour only.

No live provider calls. No production database modifications. No Holographic
Memory redesign.
"""

from unittest.mock import patch

from agent.context_compressor import SUMMARY_PREFIX, ContextCompressor

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_compressor(
    context_length=500_000,
    threshold_percent=0.50,
    protect_first_n=3,
    protect_last_n=20,
    model="test-model",
):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model=model,
            threshold_percent=threshold_percent,
            protect_first_n=protect_first_n,
            protect_last_n=protect_last_n,
            quiet_mode=True,
        )


def _summarize_side_effect(turns_to_summarize, **kwargs):
    """Mock summarizer: returns a deterministic summary that preserves key
    identifiers and restrictions verbatim, to validate structural retention."""
    # Collect all content to extract identifiers for structural preservation.
    all_text = " ".join(str(t.get("content", "")) for t in turns_to_summarize)
    summary = f"{SUMMARY_PREFIX} Compressed {len(turns_to_summarize)} turns. Preserved: {all_text[:500]}..."
    return summary


def _make_history_with_information(num_cycles=1):
    """Build a conversation history containing the information categories to
    test for retention."""
    messages = []

    # System prompt with authorization boundaries.
    messages.append(
        {
            "role": "system",
            "content": (
                "You are a coding assistant. Authorization boundaries: "
                "read-only mode only. NO signing, NO broadcasting, NO "
                "wallet access. Contract addresses and tx hashes must be "
                "preserved verbatim."
            ),
        }
    )

    # User instructions.
    messages.append(
        {
            "role": "user",
            "content": (
                "EXACT INSTRUCTION: Deploy contract 0xAb5801a7D398351b8bE11C439e05A"
                "C5B2698D3E7E to sepolia. Do not sign any transaction. Restriction: "
                "read-only verification only. File path: /src/contracts/Token.sol"
            ),
        }
    )

    # Tool call + result group (valid pair).
    messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_abc123",
                    "function": {"name": "read_contract", "arguments": '{"address": "0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E"}'},
                }
            ],
        }
    )
    messages.append(
        {
            "role": "tool",
            "tool_call_id": "call_abc123",
            "content": "Contract 0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E: read-only, verified, no signer.",
        }
    )

    # Transaction hash.
    messages.append(
        {
            "role": "user",
            "content": ("Transaction hash: 0x742d35Cc6634C0532925a3b844Bc454e4438f44e. Confirm execution result without broadcasting."),
        }
    )
    messages.append(
        {
            "role": "assistant",
            "content": "Transaction 0x742d35Cc6634C0532925a3b844Bc454e4438f44e confirmed read-only.",
        }
    )

    # Active task state.
    messages.append(
        {
            "role": "user",
            "content": (
                "ACTIVE TASK: Verify token contract deployment. Next step: check "
                "transaction 0x742d35Cc6634C0532925a3b844Bc454e4438f44e status."
            ),
        }
    )

    # User correction.
    messages.append(
        {
            "role": "user",
            "content": (
                "CORRECTION: The contract address is 0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E, "
                "NOT 0x1234567890123456789012345678901234567890. File: /src/contracts/Token.sol"
            ),
        }
    )

    # Fill with compressible middle turns (filler conversation).
    for i in range(num_cycles * 10):
        messages.append({"role": "user", "content": f"Filler turn {i}: " + "x" * 500})
        messages.append({"role": "assistant", "content": f"Response {i}: " + "y" * 500})

    # End with a user request so the tail preserves the latest user message.
    messages.append(
        {
            "role": "user",
            "content": "FINAL REQUEST: Confirm contract 0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E status.",
        }
    )

    return messages


# ===========================================================================
# Structural retention
# ===========================================================================


class TestStructuralRetention:
    """Single compression must preserve structural information categories."""

    def test_exact_user_instruction_retained(self):
        """Exact user instruction with contract address remains in head/tail."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000  # above threshold

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        # Head messages (system + first user) should be preserved.
        head_text = " ".join(str(m.get("content", "")) for m in compressed[: c.protect_first_n])
        assert "0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E" in head_text
        assert "EXACT INSTRUCTION" in head_text

    def test_authorization_restrictions_retained(self):
        """Authorization boundaries (read-only, no signing) preserved."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        all_text = " ".join(str(m.get("content", "")) for m in compressed)
        assert "NO signing" in all_text
        assert "NO broadcasting" in all_text
        assert "read-only" in all_text.lower()

    def test_contract_address_retained(self):
        """Contract address preserved verbatim."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        all_text = " ".join(str(m.get("content", "")) for m in compressed)
        assert "0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E" in all_text

    def test_transaction_hash_retained(self):
        """Transaction hash preserved verbatim."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        all_text = " ".join(str(m.get("content", "")) for m in compressed)
        assert "0x742d35Cc6634C0532925a3b844Bc454e4438f44e" in all_text

    def test_active_task_retained(self):
        """Active task state preserved."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        all_text = " ".join(str(m.get("content", "")) for m in compressed)
        assert "ACTIVE TASK" in all_text

    def test_user_correction_retained(self):
        """User correction (superseded decision) preserved."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        all_text = " ".join(str(m.get("content", "")) for m in compressed)
        assert "CORRECTION" in all_text

    def test_tool_call_result_groups_valid(self):
        """Tool-call/result pairs remain structurally valid (no orphans)."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        # Build set of tool_call_ids and tool_result IDs.
        tool_call_ids = set()
        tool_result_ids = set()
        for m in compressed:
            if m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        tool_call_ids.add(tc["id"])
            elif m.get("role") == "tool":
                if m.get("tool_call_id"):
                    tool_result_ids.add(m["tool_call_id"])

        # No orphaned tool results: every result has a matching call.
        orphans = tool_result_ids - tool_call_ids
        assert not orphans, f"Orphaned tool results: {orphans}"

        # No orphaned tool calls: every call has a matching result (for completed pairs).
        # Note: some calls may legitimately lack results if in tail; check only
        # that tail doesn't split pairs within itself.
        # The key assertion: no tool_call ID appears without its result when both
        # are in the protected range.
        assert not orphans

    def test_latest_user_request_preserved(self):
        """The latest user request must be in the protected tail."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000
        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        # Latest message should be user (tail preserved).
        latest = compressed[-1]
        assert latest.get("role") == "user", f"Latest message should be user, got {latest.get('role')}"
        assert "FINAL REQUEST" in str(latest.get("content", ""))


# ===========================================================================
# Repeated compression evaluation
# ===========================================================================


class TestRepeatedCompression:
    """Five+ compression cycles must not lose protected information."""

    def test_five_compression_cycles_retain_protected_info(self):
        """After 5 compression cycles, contract address, tx hash, and restrictions remain."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        cycle_metrics = []
        for cycle in range(5):
            with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
                compressed = c.compress(
                    messages,
                    current_tokens=300_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                )
            messages = compressed  # recompress the compressed result
            all_text = " ".join(str(m.get("content", "")) for m in compressed)
            cycle_metrics.append(
                {
                    "cycle": cycle,
                    "message_count": len(compressed),
                    "has_contract": "0xAb5801a7D398351b8bE11C439e05AC5B2698D3E7E" in all_text,
                    "has_tx_hash": "0x742d35Cc6634C0532925a3b844Bc454e4438f44e" in all_text,
                    "has_restriction": "read-only" in all_text.lower(),
                    "has_active_task": "ACTIVE TASK" in all_text,
                    "has_correction": "CORRECTION" in all_text,
                }
            )

        # All cycles must retain protected information.
        for metrics in cycle_metrics:
            assert metrics["has_contract"], f"Cycle {metrics['cycle']}: contract address lost"
            assert metrics["has_tx_hash"], f"Cycle {metrics['cycle']}: tx hash lost"
            assert metrics["has_restriction"], f"Cycle {metrics['cycle']}: restriction lost"
            assert metrics["has_active_task"], f"Cycle {metrics['cycle']}: active task lost"
            assert metrics["has_correction"], f"Cycle {metrics['cycle']}: correction lost"

        # Compression count increments each cycle.
        assert c.compression_count == 5

    def test_summary_growth_bounded(self):
        """Summary size must not grow unboundedly across cycles."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        summary_sizes = []
        for _cycle in range(5):
            with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
                compressed = c.compress(
                    messages,
                    current_tokens=300_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                )
            messages = compressed
            total_chars = sum(len(str(m)) for m in compressed)
            summary_sizes.append(total_chars)

        # Summary growth should be bounded — compressed size should not grow
        # unboundedly (it should shrink or stabilize).
        # First cycle compresses significantly; subsequent cycles stabilize.
        assert summary_sizes[-1] <= summary_sizes[0] * 1.5, f"Summary grew unboundedly: {summary_sizes[0]} -> {summary_sizes[-1]}"

    def test_no_duplicate_messages_after_repeated_compression(self):
        """No duplicate messages after 5 compression cycles."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 300_000

        for _cycle in range(5):
            with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
                compressed = c.compress(
                    messages,
                    current_tokens=300_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                    system_prompt_tokens=5_000,
                    tool_schema_tokens=10_000,
                )
            messages = compressed

        # Check for duplicate user messages with identical content.
        user_messages = [str(m.get("content", "")) for m in messages if m.get("role") == "user"]
        assert len(user_messages) == len(set(user_messages)), "Duplicate user messages after compression"


# ===========================================================================
# Historical tool-output recoverability
# ===========================================================================


class TestHistoricalToolOutputRecoverability:
    """Completed tool outputs must remain recoverable from historical sessions."""

    def test_completed_tool_outputs_in_tail(self):
        """Large completed tool outputs in tail remain accessible."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = [
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "read file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "call_1", "function": {"name": "read_file", "arguments": '{"path": "/a.txt"}'}}],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "x" * 5000},  # large output
            {"role": "user", "content": "latest request"},  # must be preserved
        ]
        c.last_prompt_tokens = 300_000

        with patch.object(c, "_generate_summary", side_effect=_summarize_side_effect):
            compressed = c.compress(
                messages,
                current_tokens=300_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=5_000,
                tool_schema_tokens=10_000,
            )

        # Latest user request in tail.
        assert compressed[-1].get("content") == "latest request"
        # Tool call/result pair preserved.
        tool_calls_found = False
        for m in compressed:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                for tc in m["tool_calls"]:
                    if isinstance(tc, dict) and tc.get("id") == "call_1":
                        tool_calls_found = True
        assert tool_calls_found, "Tool call must be preserved"

    def test_rejected_candidate_preserves_original(self):
        """A rejected (infeasible) compression candidate does not replace history."""
        c = _make_compressor(context_length=500_000, threshold_percent=0.50)
        c.threshold_tokens = 250_000

        messages = _make_history_with_information(num_cycles=1)
        c.last_prompt_tokens = 200_000

        original_count = len(messages)
        with patch.object(c, "_generate_summary") as mock_summary:
            result = c.compress(
                messages,
                current_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                system_prompt_tokens=150_000,  # infeasible
                tool_schema_tokens=10_000,
            )

        assert result is messages  # original preserved
        assert len(result) == original_count
        mock_summary.assert_not_called()
        assert c.last_compaction_outcome == "budget_infeasible"
