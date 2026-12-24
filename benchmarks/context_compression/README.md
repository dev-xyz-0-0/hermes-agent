# Context Compression Benchmarks

Benchmarks for the Hermes Agent adaptive context compression system.

## Scenarios

1. Long conversational session
2. Large source-code investigation
3. Repeated shell output
4. Large blockchain RPC responses
5. Multi-step autonomous coding tasks
6. Memory-heavy conversation
7. Provider switching
8. Summarization provider outage
9. Streaming stalls
10. Session restart during compression

## Usage

```bash
# Run all benchmarks with mocked providers
.venv/bin/python benchmarks/context_compression/run_benchmarks.py

# Run a specific scenario
.venv/bin/python benchmarks/context_compression/run_benchmarks.py --scenario long_conversation
```

## Output

Results are written to `benchmarks/context_compression/results/` as JSON files.

## Performance targets

| Metric | Target |
|--------|--------|
| Peak context reduction (tool-heavy) | >= 30% |
| Fixed overhead reduction | >= 30% |
| Repeated summary input reduction | >= 50% |
| Oversized requests dispatched | 0 |
| Unresolved tool-call groups lost | 0 |
| Cross-namespace data leaks | 0 |
| Duplicate side-effecting tool executions | 0 |

Mocked providers are used for reproducible mandatory tests. Live-provider benchmarks require explicit authorization and credentials.