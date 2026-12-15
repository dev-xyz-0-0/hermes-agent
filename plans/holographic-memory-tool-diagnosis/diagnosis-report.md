# Holographic Memory Tool Diagnosis Report

**Date:** 2026-12-15
**Session:** Telegram DM with Bernard (chat 298776205)
**Error:** `WARNING: Tool memory returned error — "Memory is not available. It may be disabled in config or this environment."`
**Observed:** 2026-12-15 12:41:54 in agent.log line 317 / errors.log line 48
**Status:** Diagnosis only — no production code, config, or database modifications made

---

## 1. Error Source and Execution Trace

### Exact Error Source

**File:** `/home/ubuntu/.hermes/hermes-agent/tools/memory_tool.py`
**Lines:** 439–452

```python
def memory_tool(
    action: str,
    target: str = "memory",
    content: str = None,
    old_text: str = None,
    store: Optional[MemoryStore] = None,
) -> str:
    ...
    if store is None:
        return tool_error("Memory is not available. It may be disabled in config or this environment.", success=False)
```

The `memory_tool` function requires a `MemoryStore` instance passed via the `store` parameter. When `store is None`, it immediately returns the error.

### Tool Registration (expects `store` kwarg injection)

**File:** `tools/memory_tool.py`, lines 544–556

```python
registry.register(
    name="memory",
    toolset="memory",
    schema=MEMORY_SCHEMA,
    handler=lambda args, **kw: memory_tool(
        action=args.get("action", ""),
        target=args.get("target", "memory"),
        content=args.get("content"),
        old_text=args.get("old_text"),
        store=kw.get("store")),
    check_fn=check_memory_requirements,
    emoji="🧠",
)
```

The registry handler passes `store=kw.get("store")` — it expects the tool executor to inject a `MemoryStore` instance as the `store` keyword argument. If the executor does not inject it, `store=None` and the error is returned.

### Agent-Loop Interception

**File:** `model_tools.py`, line 365

```python
_AGENT_LOOP_TOOLS = {"todo", "memory", "session_search", "delegate_task"}
```

**File:** `model_tools.py`, lines 498–499

```python
if function_name in _AGENT_LOOP_TOOLS:
    return json.dumps({"error": f"{function_name} must be handled by the agent loop"})
```

The `memory` tool is **not** dispatched through the normal `registry.dispatch` path. `handle_function_call` returns a stub error. The actual execution is intercepted by `run_agent.py` before normal tool dispatch.

### Tool Executor Dispatch (where `store` should be injected)

**File:** `agent/tool_executor.py`, lines 209–218 (sequential path)

```python
elif function_name == "memory":
    target = function_args.get("target", "memory")
    from tools.memory_tool import memory_tool as _memory_tool
    result = _memory_tool(
        action=function_args.get("action"),
        target=target,
        content=function_args.get("content"),
        old_text=function_args.get("old_text"),
        store=memory_store,       # <-- injected from caller
    )
```

**File:** `agent/tool_executor.py`, lines 711–720 (concurrent path)

```python
elif function_name == "memory":
    ...
    function_result = _memory_tool(
        ...
        store=runtime._memory_store,   # <-- injected from runtime
    )
```

Both code paths pass `store=memory_store` / `store=runtime._memory_store`. The value originates from `run_agent.py` line 4470:

```python
memory_store=self._memory_store,
```

### Where `self._memory_store` Is Set

**File:** `run_agent.py`, lines 1026–1049

```python
self._memory_store = None                                          # line 1026 — always None initially
...
if not skip_memory:                                                # line 1033
    try:
        mem_config = _agent_cfg.get("memory", {})
        self._memory_enabled = mem_config.get("memory_enabled", False)
        self._user_profile_enabled = mem_config.get("user_profile_enabled", False)
        ...
        if self._memory_enabled or self._user_profile_enabled:     # line 1040
            from tools.memory_tool import MemoryStore
            self._memory_store = MemoryStore(...)                  # line 1043
            self._memory_store.load_from_disk()                    # line 1047
    except Exception:
        pass  # Memory is optional -- don't break agent init       # line 1048-1049 — SILENTLY swallows any error
```

`self._memory_store` is None unless:
1. `skip_memory` is False (default), AND
2. `memory_enabled` or `user_profile_enabled` is True in config, AND
3. `MemoryStore()` construction and `load_from_disk()` succeed without exception

If step 3 throws any exception, it is **silently swallowed** by `except Exception: pass`, leaving `self._memory_store = None`.

### Complete Call Path at Failure Time

1. User sends message on Telegram → gateway `_handle_message_with_agent` → agent `run_conversation`
2. Model generates a `memory` tool call
3. `handle_function_call` (model_tools.py:498) returns stub: `"memory must be handled by the agent loop"`
4. `run_agent.py` `_invoke_tool` (line 4458) → `invoke_tool` (tool_executor.py:173) with `memory_store=self._memory_store`
5. `invoke_tool` matches `function_name == "memory"` (line 209 or 711)
6. Calls `_memory_tool(store=memory_store)` where `memory_store = self._memory_store`
7. `self._memory_store` is `None` → `memory_tool` returns `{"error": "Memory is not available...", "success": false}`
8. `detect_tool_failure_fn` detects the error result
9. `tool_executor.py:506` logs: `WARNING: Tool memory returned error (0.00s): {"error": "Memory is not available...", "success": false}`

---

## 2. Holographic Compatibility Analysis

### Two Separate Memory Systems

The Hermes agent has **two independent memory subsystems** that are NOT integrated:

| Subsystem | Tool Name | Backend | Registration Path | Status in Production |
|-----------|-----------|---------|-------------------|---------------------|
| Built-in memory | `memory` | `MemoryStore` (file-backed: MEMORY.md/USER.md) | Central registry + `invoke_tool` interception | **FAILING** — `store=None` |
| Holographic memory | `fact_store` | SQLite + HRR vector store (`/home/ubuntu/.hermes/memory_store.db`) | `MemoryManager` → `HolographicMemoryProvider` | **OPERATIONAL** — 101 facts active |

### Key Files

- **Built-in `memory` tool:** `tools/memory_tool.py` — `MemoryStore` class, `memory_tool()` function
- **Built-in provider adapter:** `agent/builtin_memory_provider.py` — `BuiltinMemoryProvider` wraps `MemoryStore` but `get_tool_schemas()` returns `[]` (line 84–91): the `memory` tool is NOT registered through the provider system
- **Holographic provider:** `plugins/memory/holographic/__init__.py` — `HolographicMemoryProvider`, registers only `fact_store` (line 145), `handle_tool_call` only handles `fact_store` (line 1559–1560)
- **MemoryManager:** `agent/memory_manager.py` — orchestrates builtin + external providers, routes `fact_store` to Holographic

### Does Holographic Replace `memory`?

**No.** Confirmed by:
- `BuiltinMemoryProvider.get_tool_schemas()` returns `[]` (builtin_memory_provider.py:84–91) with comment: "The `memory` tool is an agent-level intercepted tool, handled specially in run_agent.py before normal tool dispatch. It's not part of the standard tool registry."
- `HolographicMemoryProvider.get_tool_schemas()` registers only `fact_store` (holographic/__init__.py:1513)
- The `memory` tool schema is registered in the central registry (memory_tool.py:544) and intercepted by `invoke_tool` in tool_executor.py
- `MemoryManager.handle_tool_call` (memory_manager.py:243–261) routes via `_tool_to_provider`, which does NOT include `memory` because `BuiltinMemoryProvider.get_tool_schemas()` returns empty

### Is `memory` Intentionally Unavailable with Holographic?

**Not intentionally.** The `memory` tool is designed to work alongside any external provider. The `BuiltinMemoryProvider` is "always registered first and cannot be removed" (memory_manager.py:7). The `memory` tool should function independently of which external provider is active.

The failure occurs because `self._memory_store` (the file-backed `MemoryStore` backing the `memory` tool) is None, NOT because Holographic is active. Holographic and the built-in `memory` tool are supposed to coexist.

### Should `memory` Coexist with `fact_store`?

**Yes.** They serve different purposes:
- `memory` (file-backed): agent's personal notes, user preferences, project conventions — injected into system prompt as frozen snapshot
- `fact_store` (Holographic): semantic fact retrieval with trust scoring, auto-recall, trigram search

Both should be available simultaneously. The `memory` tool failure indicates a bug in the `MemoryStore` initialization path, not an intentional incompatibility.

### Is There a Genuine Loss of Memory Functionality?

**Partially.** The `fact_store` / Holographic subsystem is fully operational (101 facts, trigram search, auto-recall all working). The built-in `memory` tool (MEMORY.md/USER.md file-backed storage) is unavailable. Users cannot add/replace/remove entries in the built-in memory store via the `memory` tool, but automatic memory recall through `fact_store` works normally.

---

## 3. Root Cause

### Confirmed Root Cause

`self._memory_store` is `None` when the `memory` tool is invoked via `invoke_tool`, because `MemoryStore()` was not successfully created during `AIAgent.__init__`.

### Contributing Conditions

The `_memory_store` creation block (run_agent.py:1033–1049) has **silent exception swallowing**:

```python
except Exception:
    pass  # Memory is optional -- don't break agent init
```

Any exception during:
1. `MemoryStore()` construction, or
2. `self._memory_store.load_from_disk()`

…is caught and silently ignored, leaving `self._memory_store = None`.

### Most Likely Trigger (Hypothesis, Not Confirmed)

Given that `memory_enabled: true` and `user_profile_enabled: true` are both set in `~/.hermes/config.yaml` (lines 213–214), and no `skip_memory=True` is passed in the main gateway agent creation path (gateway/run.py:8035), the `_memory_store` creation should succeed. The silent exception handler suggests an unexpected runtime condition prevented initialization, such as:

- `get_hermes_home()` returning an unexpected path (e.g., if `HERMES_HOME` env var is set differently in the gateway process vs. the CLI process)
- File permission issue on `~/.hermes/memories/` directory
- `MEMORY.md` or `USER.md` file corruption causing `_read_file` to fail (though `_read_file` handles missing files gracefully)

This cannot be confirmed without reproducing in the exact gateway runtime environment, which is outside the scope of this diagnosis (no production modifications allowed).

### Why fact_store Is Unaffected

`fact_store` is handled by `HolographicMemoryProvider` through `MemoryManager.handle_tool_call`, which is completely independent of `self._memory_store`. The Holographic provider initializes its own SQLite database (`/home/ubuntu/.hermes/memory_store.db`) and HRR vector store. This is confirmed by:
- `fact_store` diagnostics: `use_trigram: true`, facts=101, active=101
- All 8 Phase 2 retrieval tests passed successfully
- No SQLite errors in gateway.log or agent.log

---

## 4. Reproduction

### Confirmed Reproduction (Unit Level)

**File:** `tests/tools/test_memory_tool.py`, lines 235–238

```python
def test_no_store_returns_error(self):
    result = json.loads(memory_tool(action="add", content="test"))
    assert result["success"] is False
    assert "not available" in result["error"]
```

This test directly calls `memory_tool()` without `store`, confirming the error path exists by design.

### Not Reproduced (Integration Level)

No test reproduces the full integration path:
1. Agent created with `skip_memory=False`, `memory_enabled=True`
2. `invoke_tool("memory", ..., memory_store=agent._memory_store)` called
3. Verifies `store` is properly injected and not None

Test fixtures `agent` and `agent_with_memory_tool` (test_run_agent.py:44–79) both use `skip_memory=True`, so `_memory_store` is always None in tests. Tests that invoke the memory tool patch `memory_tool` entirely (test_run_agent.py:1083, 1090), bypassing the real `store=None` check.

### Cannot Reproduce in Production (Per Constraints)

No service restarts, config changes, or code modifications are permitted. The exact runtime state of `self._memory_store` at 12:41:54 cannot be inspected post-facto from logs alone.

---

## 5. User-Facing Impact and Severity

| Aspect | Impact |
|--------|--------|
| `memory` tool (add/replace/remove MEMORY.md/USER.md entries) | **Unavailable** — returns "Memory is not available" |
| `fact_store` / Holographic search | **Fully operational** — 101 facts, trigram search, auto-recall all working |
| Automatic memory recall via normal conversation | **Partially operational** — Holographic facts are recalled automatically; built-in memory tool writes fail |
| System prompt injection of MEMORY.md/USER.md | **Degraded** — built-in memory entries cannot be added mid-session, but existing snapshot (frozen at load) is still included if `_memory_store` was loaded |
| Namespace isolation, trust thresholds | **Unaffected** — Holographic provider enforces these correctly |

**Severity:** Moderate. The `memory` tool is unavailable, but `fact_store` (Holographic) provides equivalent and superior memory functionality (semantic search, trust scoring, auto-recall, trigram). The built-in `memory` tool's loss is a regression but not a total outage.

---

## 6. Recommended Fix

### Minimal Fix

**File:** `run_agent.py`, lines 1048–1049

Replace the silent `except Exception: pass` with targeted error handling that logs the failure and degrades gracefully:

```python
except Exception as e:
    logger.warning(
        "Failed to initialize built-in MemoryStore: %s. "
        "The 'memory' tool will be unavailable. "
        "Holographic/fact_store memory is unaffected.",
        e,
    )
```

**Rationale:** The current `except Exception: pass` silently swallows initialization failures, making the issue invisible in logs. Adding a warning log makes the failure observable without changing behavior.

### Alternative: Fail-Open with Degraded Memory Tool

**File:** `tools/memory_tool.py`, lines 451–452

Change the error message to be more actionable:

```python
if store is None:
    return tool_error(
        "Memory is not available. The built-in MemoryStore failed to initialize. "
        "Check gateway logs for MemoryStore initialization errors. "
        "Holographic/fact_store memory remains available.",
        success=False,
    )
```

**Rationale:** Helps operators distinguish between "memory disabled in config" vs. "MemoryStore initialization failure."

### Alternative: Remove Silent Exception Swallowing

**File:** `run_agent.py`, lines 1048–1049

Remove the `try/except` entirely so initialization failures propagate as agent startup errors. This would make the issue immediately visible but could prevent the agent from starting if MemoryStore has a transient issue.

**Trade-off:** More visible but less resilient. Not recommended for production without additional safeguards.

### Recommended Approach

Apply the **minimal fix** (add warning log) in `run_agent.py`. This:
- Preserves existing Holographic Memory behavior (no changes to `fact_store`)
- Avoids duplicating memory storage (no new data model)
- Makes the failure observable in logs
- Does not change runtime behavior (still degrades gracefully)

---

## 7. Implementation and Test Plan

### Implementation Steps

1. **Add warning log** in `run_agent.py` at line 1048–1049 (replace `pass` with `logger.warning(...)`)
2. **Optionally improve error message** in `tools/memory_tool.py:451–452` to distinguish config-disabled vs. init-failure
3. **Verify** `fact_store` diagnostics remain clean after change (no regression)

### Required Regression Tests

**New test:** `tests/run_agent/test_memory_store_init.py` (or add to existing `test_memory_provider.py`)

```python
def test_memory_store_init_failure_is_logged_and_graceful(caplog, monkeypatch):
    """When MemoryStore() fails, _memory_store stays None and a warning is logged."""
    from run_agent import AIAgent
    import tools.memory_tool as mt
    
    def failing_init(*args, **kwargs):
        raise RuntimeError("simulated init failure")
    monkeypatch.setattr(mt.MemoryStore, "__init__", failing_init)
    
    with caplog.at_level(logging.WARNING):
        agent = AIAgent(api_key="test", skip_memory=False, skip_context_files=True)
    
    assert agent._memory_store is None
    assert "Failed to initialize built-in MemoryStore" in caplog.text
```

**New integration test:** `tests/run_agent/test_memory_tool_invoke.py`

```python
def test_invoke_tool_memory_with_store():
    """When _memory_store is set, invoke_tool passes it through to memory_tool."""
    from agent.tool_executor import invoke_tool
    from tools.memory_tool import MemoryStore
    
    store = MemoryStore()
    store.load_from_disk()
    
    result = invoke_tool(
        "memory", {"action": "add", "target": "memory", "content": "test fact"},
        "task-1", memory_store=store, memory_manager=None,
        handle_function_call_fn=lambda *a, **k: '{"error": "not reached"}',
    )
    
    assert json.loads(result)["success"] is True
```

**New integration test:** `tests/run_agent/test_memory_tool_no_store.py`

```python
def test_invoke_tool_memory_without_store_returns_error():
    """When _memory_store is None, invoke_tool returns 'Memory is not available'."""
    from agent.tool_executor import invoke_tool
    
    result = invoke_tool(
        "memory", {"action": "add", "target": "memory", "content": "test fact"},
        "task-1", memory_store=None, memory_manager=None,
        handle_function_call_fn=lambda *a, **k: '{"error": "not reached"}',
    )
    
    parsed = json.loads(result)
    assert parsed["success"] is False
    assert "not available" in parsed["error"]
```

**Existing test to maintain:** `tests/tools/test_memory_tool.py:235–238` (`test_no_store_returns_error`) — already covers the direct `memory_tool(store=None)` path.

### Test Coverage Gap to Address

No existing test verifies that `_memory_store` is properly created when `memory_enabled: true` and `skip_memory=False`, and that `invoke_tool` receives a non-None `store`. This gap should be closed with an integration test using the real config loading path.

---

## 8. Deployment and Rollback Considerations

### Deployment

- The fix is a single log statement change in `run_agent.py` — no behavior change, no restart required for correctness (though a restart would be needed to pick up the code change)
- No database changes, no config changes, no new dependencies
- Safe to deploy alongside existing Holographic Memory

### Rollback

- Revert the single log statement change in `run_agent.py`
- No data migration needed
- No state to clean up

### Compatibility

- Preserves `fact_store` / Holographic Memory operation (zero changes to `plugins/memory/holographic/`)
- Preserves built-in `memory` tool behavior when `_memory_store` is properly initialized
- Does not duplicate memory storage — both systems continue to use their existing backends

---

## 9. GO / CONDITIONAL GO / NO-GO

### CONDITIONAL GO

**Recommendation:** PROCEED with the minimal fix (add warning log in `run_agent.py:1048–1049`), conditional on:

1. **First confirm the root cause** by checking whether `MemoryStore()` initialization can fail in the production gateway environment (e.g., check `HERMES_HOME` env var, `~/.hermes/memories/` directory permissions, `MEMORY.md`/`USER.md` file integrity). The silent `except Exception: pass` makes this currently invisible.

2. **Add the warning log** so future failures are observable — this is strictly a no-behavior-change improvement.

3. **Add regression tests** (as specified in Section 7) to prevent recurrence.

**DO NOT** proceed with any fix that:
- Modifies `plugins/memory/holographic/` (could break `fact_store`, which is working)
- Changes `memory_enabled` or `user_profile_enabled` config defaults
- Removes the graceful degradation (agent should still start even if MemoryStore fails)

**Rationale:** The `memory` tool failure is a degradation, not an outage. `fact_store` (Holographic) provides equivalent memory functionality. The priority is making the failure observable (via logging) and preventing silent regression, not changing production behavior.

---

## Appendix: Evidence Summary

| Evidence | Source | Confirmed? |
|----------|--------|------------|
| Error message at `memory_tool.py:451–452` | Code read | Yes |
| `store=kw.get("store")` in registry handler | `memory_tool.py:544–556` | Yes |
| `memory` in `_AGENT_LOOP_TOOLS` | `model_tools.py:365` | Yes |
| `invoke_tool` passes `store=memory_store` | `tool_executor.py:217, 719` | Yes |
| `run_agent.py:4470` passes `memory_store=self._memory_store` | Code read | Yes |
| `self._memory_store = None` at init | `run_agent.py:1026` | Yes |
| `except Exception: pass` swallows init errors | `run_agent.py:1048–1049` | Yes |
| `config.yaml memory_enabled: true` | Config read (line 213) | Yes |
| `config.yaml user_profile_enabled: true` | Config read (line 214) | Yes |
| No `skip_memory=True` in main gateway agent creation | `gateway/run.py:8035–8058` | Yes |
| Holographic provider registered with 2 tools | `agent.log:310` | Yes |
| `fact_store` diagnostics: `use_trigram: true`, facts=101 | `fact_store diagnostics` tool | Yes |
| All 8 Phase 2 retrieval tests passed | fact_store searches | Yes |
| No SQLite/trigram errors in gateway.log | Log read | Yes |
| `BuiltinMemoryProvider.get_tool_schemas()` returns `[]` | `builtin_memory_provider.py:84–91` | Yes |
| `HolographicMemoryProvider` only handles `fact_store` | `holographic/__init__.py:1513–1560` | Yes |
| Test `test_no_store_returns_error` exists | `test_memory_tool.py:235–238` | Yes |
| Test fixtures use `skip_memory=True` | `test_run_agent.py:55, 76` | Yes |
| No integration test for `_memory_store` creation + `invoke_tool` | Test search | Yes (gap identified) |
