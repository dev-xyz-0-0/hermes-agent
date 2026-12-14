# C v1.1C — Tool Lifecycle Correctness

**Class:** VERIFIED BY SOURCE / VERIFIED BY TEST

## Event contract

| Field | Source | Notes |
|---|---|---|
| `event_type` | `"tool.completed"` | |
| `tool_name` | function name | `_`-prefix filtered |
| `duration` | wall clock around invoke | float seconds |
| `is_error` | `_detect_tool_failure(name, result)` | heuristic, not exit-or-acles |

## Failure semantics (important limitation)

`_detect_tool_failure` (`agent/display.py:770–815`):

| Case | Detected as error? |
|---|---|
| terminal `exit_code != 0` | Yes |
| JSON `success: false` / `error` set | Yes (incl. MCP envelope) |
| memory capacity full | Yes (`[full]`) |
| plain text starts with `Error` | Yes |
| tool succeeds but returns app-level “not found” without those shapes | **May show ✅** |
| empty / unstructured success | ✅ |

**Documented limitation:** UI reflects executor heuristic, not ground-truth domain success. Do **not** invent stronger semantics without tool-schema changes.

Renderer uses `is_error` only — never re-executes tools. Progress failures cannot retrigger tools (queue put only).

## Scenarios

| Scenario | Expected | Status |
|---|---|---|
| Successful complete | ✅ name · dur | VERIFIED BY TEST |
| Failed complete | ❌ name · dur | VERIFIED BY TEST |
| Duration accuracy | measured around `_invoke_tool` | VERIFIED BY SOURCE |
| Parallel batch | concurrent executor fires started for all then completed per result order | VERIFIED BY SOURCE + TEST (`test_parallel_tool_completions_are_independent`) |
| Same tool twice | both completed lines (no new-mode suppress on complete) | VERIFIED BY SOURCE |
| Duplicate complete events | would render twice if producer duplicated (producer does not) | INFERRED |
| Cancel / interrupt sequential | remaining tools skipped with cancel results | pre-existing |
| Concurrent mid-flight cancel | futures not cancelled (pre-existing weak cancel) | documented limitation |
| Approval reject/timeout | tool path returns error JSON → likely ❌ | INFERRED from approval + detect |
| MCP failure | success/error envelope → ❌ | VERIFIED BY SOURCE heuristic |
| Recovery after completed tools | checkpoint tracks completed_tool_ids; C v1 does not change | VERIFIED BY SOURCE (no touch) |

## No side-effect replay

Progress path:

1. Sync callback from tool worker  
2. `queue.Queue.put` only  
3. Async edit/send  

Exceptions swallowed at fire sites (`tool_executor` debug; `_fire_*` pass). **No re-entry into tool dispatch.**

## Tests added/used

- `test_tool_completed_renders_success_and_failure_lines`
- `test_parallel_tool_completions_are_independent`
- config matrix completed expectations
