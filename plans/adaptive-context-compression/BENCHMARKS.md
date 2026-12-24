# Benchmarks — Context Compression

## Benchmark scenarios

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

## Metrics

- Peak request tokens
- Average request tokens
- Fixed overhead
- Compression frequency
- Compression latency
- Summary-model calls
- Tokens reclaimed
- Recovery success rate
- Streaming stall rate
- Task-state preservation
- p50/p95/p99 local processing latency
- Artifact storage consumption

## Performance targets (evaluation targets, not guaranteed)

- >= 30% reduction in peak context usage on tool-heavy workloads
- >= 30% reduction in fixed overhead where dynamic tool loading feasible
- >= 50% reduction in repeated summary input on long-running sessions
- Zero oversized requests dispatched in deterministic tests
- Zero unresolved tool-call groups lost
- Zero cross-namespace data leaks
- Zero duplicate side-effecting tool executions
- No significant regression when adaptive mode disabled

## Directory

`benchmarks/context_compression/` — run_benchmarks.py, fixtures/, results/
