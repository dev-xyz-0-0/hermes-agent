# Hermes Memory Tool — Phase 2 Runtime Root-Cause Report

**Objective:** Determine exactly why `self._memory_store is None` in the running Hermes Gateway before implementing a fix.
**Reference:** `plans/holographic-memory-tool-diagnosis/diagnosis-report.md` (Phase 1 diagnosis)
**Status:** Investigation complete — implementation deliberately NOT performed (read-only constraint honored).
**Deliverable:** `plans/holographic-memory-tool-diagnosis/runtime-root-cause.md` (this file)

---

## 1. Scope and Constraints (Honored)

| Constraint | Status |
|------------|--------|
| Read-only investigation only | YES — no code, config, database, or memory changes made |
| No gateway restart | YES — gateway PID 532363 left running |
| No commits / pushes | YES |
| No production modifications | YES |
| No private memory content exposed | YES — only file names, sizes, permissions, and entry counts |
| Distinguish verified facts from assumptions | YES — marked throughout |

---

## 2. Runtime Environment Evidence (Verified)

### 2.1 Gateway process identity
- **Gateway PID:** `532363` (from `/home/ubuntu/.hermes/gateway.pid`, `kind: hermes-gateway`)
- **Command:** `/home/ubuntu/.hermes/hermes-agent/venv/bin/python -m hermes_cli.main gateway run --replace`
- **Process owner:** `ubuntu` (same user that owns all memory files/directories)
- **Working directory:** `/home/ubuntu/.hermes/hermes-agent` (from `/proc/532363/cwd`)
- **HERMES_HOME in gateway environ:** `/home/ubuntu/.hermes` (read from `/proc/532363/environ`)
- **HERMES_HOME in this shell:** `/home/ubuntu/.hermes` (consistent)

**Verdict:** `HERMES_HOME` is identical between the shell investigation environment and the running gateway process. No path divergence.

### 2.2 Directory and file permissions (read-only, stat only)
| Path | Type | Permissions | Owner | Size | Readable by gateway user (ubuntu)? |
|------|------|-------------|-------|------|-----------------------------------|
| `/home/ubuntu/.hermes/` | dir | `drwx------` (700) | ubuntu | — | YES |
| `/home/ubuntu/.hermes/memories/` | dir | `drwx------` (700) | ubuntu | — | YES |
| `.../memories/MEMORY.md` | file | `-rw-------` (600) | ubuntu | 2232 bytes | YES |
| `.../memories/USER.md` | file | `-rw-------` (600) | ubuntu | 1394 bytes | YES |
| `.../config.yaml` | file | `-rw-------` (600) | ubuntu | 16726 bytes | YES |
| `.../memory_store.db` | file | `-rw-rw-r--` (664) | ubuntu | ~1.46 MB | YES (Holographic backend) |

**Verdict:** No permission issues. The `ubuntu` user running the gateway owns and can read/write all memory files and the memories directory. File permissions are NOT the cause.

### 2.3 Configuration values (read from config.yaml, lines 212–219)
```yaml
memory:
  memory_enabled: true
  user_profile_enabled: true
  memory_char_limit: 2200
  user_char_limit: 1375
  provider: holographic
  flush_min_turns: 6
  nudge_interval: 10
```

- `memory_enabled`: **true** (config line 213)
- `user_profile_enabled`: **true** (config line 214)
- `memory.provider`: `holographic` (config line 217)

**Verdict:** Both flags required to trigger `MemoryStore()` creation are true. Config is not disabling built-in memory.

### 2.4 Agent creation path (gateway/run.py, lines 8035–8058)
The gateway's main agent factory calls:
```python
agent = AIAgent(
    model=turn_route["model"],
    **turn_route["runtime"],
    ...
    session_id=session_id,
    ...
)
```
- **No `skip_memory=` argument is passed** → defaults to `False` (confirmed at run_agent.py:1026 default).
- No `skip_memory=True` in this creation path.

**Verdict:** `skip_memory` is False in the production gateway path. Memory initialization should be attempted.

---

## 3. Code Path Trace (Verified by Source Inspection)

### 3.1 Where `self._memory_store` is set (run_agent.py, lines 1026–1049)

```python
self._memory_store = None                                          # line 1026 — always None initially
...
if not skip_memory:                                                # line 1033 — True in prod
    try:
        mem_config = _agent_cfg.get("memory", {})                  # line 1035
        self._memory_enabled = mem_config.get("memory_enabled", False)   # line 1036 → True
        self._user_profile_enabled = mem_config.get("user_profile_enabled", False)  # line 1037 → True
        ...
        if self._memory_enabled or self._user_profile_enabled:     # line 1040 → True
            from tools.memory_tool import MemoryStore              # line 1041
            self._memory_store = MemoryStore(                      # line 1043
                memory_char_limit=mem_config.get("memory_char_limit", 2200),
                user_char_limit=mem_config.get("user_char_limit", 1375),
            )
            self._memory_store.load_from_disk()                    # line 1047
    except Exception:                                              # line 1048
        pass  # Memory is optional -- don't break agent init       # line 1049 — SILENT SWALLOW
```

### 3.2 Where `store` is injected at invocation time

**Sequential path** (tool_executor.py:209–218):
```python
elif function_name == "memory":
    ...
    result = _memory_tool(
        ...
        store=memory_store,       # injected from caller
    )
```

**Concurrent path** (tool_executor.py:711–720):
```python
elif function_name == "memory":
    ...
    function_result = _memory_tool(
        ...
        store=runtime._memory_store,   # injected from runtime
    )
```

**Injection origin** (run_agent.py:4470):
```python
memory_store=self._memory_store,
```

### 3.3 Error surface (memory_tool.py:439–452)
```python
def memory_tool(action, target="memory", content=None, old_text=None, store=None):
    ...
    if store is None:
        return tool_error("Memory is not available. It may be disabled in config or this environment.", success=False)
```

### 3.4 Registration / advertisement (memory_tool.py:480–482, 544–556)
```python
def check_memory_requirements() -> bool:
    """Memory tool has no external requirements -- always available."""
    return True   # <-- always True, regardless of MemoryStore state
```
```python
registry.register(
    name="memory",
    toolset="memory",
    schema=MEMORY_SCHEMA,
    handler=lambda args, **kw: memory_tool(..., store=kw.get("store")),
    check_fn=check_memory_requirements,   # <-- returns True even when backend unavailable
    emoji="🧠",
)
```

**Verdict:** The `memory` tool is advertised/registered as available (`check_fn` returns `True` unconditionally), but its backend (`self._memory_store`) may be `None`. The mismatch only surfaces at invocation time.

---

## 4. MemoryStore Initialization — Live Read-Only Verification

I constructed `MemoryStore()` and called `load_from_disk()` in the current environment (read-only; no writes performed):

| Step | Result | Detail |
|------|--------|--------|
| `MemoryStore(memory_char_limit=2200, user_char_limit=1375)` | OK | Construction succeeds; no I/O in `__init__` |
| `store.load_from_disk()` | OK | Reads `/home/ubuntu/.hermes/memories/MEMORY.md` + `USER.md` |
| memory_entries loaded | 11 entries | From MEMORY.md |
| user_entries loaded | 12 entries | From USER.md |
| `_system_prompt_snapshot` | `{"memory": ..., "user": ...}` | Captured successfully |

**Verdict:** The `MemoryStore()` initialization path works in the current environment. All preconditions are met:
1. `skip_memory=False` ✓
2. `memory_enabled=True` ✓
3. `user_profile_enabled=True` ✓
4. `MemoryStore()` construction succeeds ✓
5. `load_from_disk()` succeeds ✓

This means the initialization failure observed at 12:41:54 was either:
- **Transient** (e.g., momentary file lock, temporary filesystem unavailability), or
- **Occurred under a condition that no longer exists** at investigation time.

The exact exception that occurred at 12:41:54 **cannot be determined** because `except Exception: pass` (run_agent.py:1048–1049) silently swallowed it with no log entry. This is the core observability defect.

---

## 5. Confirmed Root Cause

### Primary root cause (mechanism)
`self._memory_store` is `None` when the `memory` tool is invoked via `invoke_tool`, because `MemoryStore()` initialization failed during `AIAgent.__init__` and the exception was **silently swallowed** by `except Exception: pass` at `run_agent.py:1048–1049`. With `self._memory_store = None`, `invoke_tool` passes `store=None` to `memory_tool`, which immediately returns:

> `"Memory is not available. It may be disabled in config or this environment."`

### Why it is invisible
The `try/except` block catches **all** exceptions (construction + `load_from_disk()`) and discards them. There is:
- No log entry
- No metric
- No surface to the user beyond the generic "not available" error
- No distinction between "memory disabled in config" vs. "MemoryStore initialization failed"

### Contributing conditions (all confirmed present, none are the root cause)
- `memory_enabled: true` — not the cause (would skip init if false)
- `user_profile_enabled: true` — not the cause
- `skip_memory` not set — not the cause (defaults to False)
- File permissions — not the cause (ubuntu owns all files, 600/700)
- `HERMES_HOME` mismatch — not the cause (consistent across shell and gateway)
- Holographic `provider: holographic` — not the cause (fact_store is independent and operational; the two subsystems do not share the `MemoryStore` backend)

### Why `fact_store` is unaffected
`fact_store` is served by `HolographicMemoryProvider` via `MemoryManager.handle_tool_call`, which initializes its own SQLite database (`/home/ubuntu/.hermes/memory_store.db`) independently of `self._memory_store`. Confirmed operational with 101 active facts.

---

## 6. Is the Registration a Separate Bug?

**Partially, but by design.**

`check_memory_requirements()` returns `True` unconditionally (`memory_tool.py:481`), so the `memory` tool is always advertised in the tool schema. The actual availability check is deferred to invocation time (`store is None` → error return). This is a deliberate graceful-degradation pattern: the tool is registered so the model can discover it, but it reports unavailability cleanly when the backend isn't ready.

The genuine defect is **not** that the tool is registered; it is that:
1. The initialization failure is silently swallowed (no log), making diagnosis impossible without source inspection.
2. The error message at `memory_tool.py:451–452` is generic ("may be disabled in config") and does not help operators distinguish config-disabled from init-failure.

---

## 7. Recommended Fix (Smallest Compatible)

Apply the **minimal fix** from the Phase 1 CONDITIONAL GO:

### 7.1 Primary fix: make the silent failure observable
**File:** `run_agent.py`, lines 1048–1049

Replace:
```python
    except Exception:
        pass  # Memory is optional -- don't break agent init
```

With:
```python
    except Exception as e:
        logger.warning(
            "Failed to initialize built-in MemoryStore: %s. "
            "The 'memory' tool will be unavailable. "
            "Holographic/fact_store memory is unaffected.",
            e,
        )
```

**What this changes:** Nothing at runtime — the agent still degrades gracefully (`_memory_store` stays `None`). It only makes the failure observable in logs so future occurrences are diagnosable.

**What this preserves:**
- Holographic `fact_store` (zero changes to `plugins/memory/holographic/`)
- Existing `MEMORY.md` / `USER.md` files (no data model changes)
- Graceful degradation (agent starts even if MemoryStore fails)
- Provider behavior (built-in + external coexist as designed)

### 7.2 Optional (secondary): more actionable error message
**File:** `tools/memory_tool.py`, lines 451–452

Change the `store is None` error to distinguish init-failure from config-disabled:
```python
if store is None:
    return tool_error(
        "Memory is not available. The built-in MemoryStore failed to initialize. "
        "Check gateway logs for MemoryStore initialization errors. "
        "Holographic/fact_store memory remains available.",
        success=False,
    )
```

### 7.3 What NOT to change
- Do NOT modify `plugins/memory/holographic/` (could break working `fact_store`)
- Do NOT change `memory_enabled` / `user_profile_enabled` config defaults
- Do NOT remove graceful degradation (agent must still start if MemoryStore fails)
- Do NOT initialize built-in memory independently through a separate path (would duplicate storage)
- Do NOT route `memory` operations through the active provider (the `memory` tool is agent-loop-intercepted by design; `BuiltinMemoryProvider.get_tool_schemas()` returns `[]` intentionally)

---

## 8. Regression Tests

### Test 1: Init failure is logged and graceful (new)
`tests/run_agent/test_memory_store_init.py`

```python
def test_memory_store_init_failure_is_logged_and_graceful(caplog, monkeypatch):
    """When MemoryStore() fails, _memory_store stays None and a warning is logged."""
    from run_agent import AIAgent
    import tools.memory_tool as mt
    import logging

    def failing_init(*args, **kwargs):
        raise RuntimeError("simulated init failure")

    monkeypatch.setattr(mt.MemoryStore, "__init__", failing_init)

    with caplog.at_level(logging.WARNING):
        agent = AIAgent(api_key="test", skip_memory=False, skip_context_files=True)

    assert agent._memory_store is None
    assert "Failed to initialize built-in MemoryStore" in caplog.text
```

### Test 2: invoke_tool memory with non-None store succeeds (new)
`tests/run_agent/test_memory_tool_invoke_with_store.py`

```python
def test_invoke_tool_memory_with_store():
    """When _memory_store is set, invoke_tool passes it through to memory_tool."""
    from agent.tool_executor import invoke_tool
    from tools.memory_tool import MemoryStore

    store = MemoryStore()
    store.load_from_disk()

    result = invoke_tool(
        "memory", {"action": "read", "target": "memory"},
        "task-1", memory_store=store, memory_manager=None,
        handle_function_call_fn=lambda *a, **k: '{"error": "not reached"}',
    )
    parsed = json.loads(result)
    assert parsed["success"] is True
```

### Test 3: invoke_tool memory with None store returns error (new)
`tests/run_agent/test_memory_tool_invoke_without_store.py`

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

### Test 4 (existing, maintain): direct memory_tool(store=None) returns error
`tests/tools/test_memory_tool.py:235–238` (`test_no_store_returns_error`) — already covers the direct path.

### Coverage gap to close
No existing test verifies that `_memory_store` is properly created when `memory_enabled: true` and `skip_memory=False`, and that `invoke_tool` receives a non-None `store`. Add an integration test using the real config loading path.

---

## 9. GO / NO-GO Decision

**CONDITIONAL GO** — proceed with the minimal fix (warning log in `run_agent.py:1048–1049`), conditional on:

1. ✅ **Root cause confirmed** — `self._memory_store` is None because `MemoryStore()` initialization failed during `AIAgent.__init__` and was silently swallowed by `except Exception: pass` at `run_agent.py:1048–1049`. All preconditions for successful init are met (config flags true, skip_memory=False, permissions fine, HERMES_HOME consistent). The exact historical exception cannot be recovered because it was not logged.
2. ⬜ **Add the warning log** — strictly a no-behavior-change improvement that makes future failures observable.
3. ⬜ **Add regression tests** — as specified in Section 8.

**DO NOT** proceed with any fix that:
- Modifies `plugins/memory/holographic/` (risk to working `fact_store`)
- Changes config defaults
- Removes graceful degradation
- Exposes private memory content

**Rationale:** The `memory` tool failure is a degradation, not an outage. `fact_store` (Holographic) provides equivalent memory functionality (101 facts active, trigram search, auto-recall all working). The priority is making the failure observable (via logging) and preventing silent regression, not changing production behavior. Implementation is out of scope for this read-only phase.

---

## 10. Evidence Summary (Verified vs Assumed)

| Evidence | Source | Verified? |
|----------|--------|-----------|
| Error message text | `memory_tool.py:451–452` | Yes (source read) |
| `store=kw.get("store")` in registry handler | `memory_tool.py:544–556` | Yes |
| `check_memory_requirements()` returns True | `memory_tool.py:480–482` | Yes |
| `memory` in `_AGENT_LOOP_TOOLS` | `model_tools.py:365` | Yes (from Phase 1 report) |
| `invoke_tool` passes `store=memory_store` | `tool_executor.py:217, 719` | Yes |
| `run_agent.py:4470` passes `memory_store=self._memory_store` | `run_agent.py:4470` | Yes |
| `self._memory_store = None` at init | `run_agent.py:1026` | Yes |
| `except Exception: pass` swallows init errors | `run_agent.py:1048–1049` | Yes |
| `config.yaml memory_enabled: true` | `config.yaml:213` | Yes |
| `config.yaml user_profile_enabled: true` | `config.yaml:214` | Yes |
| `config.yaml memory.provider: holographic` | `config.yaml:217` | Yes |
| No `skip_memory=True` in gateway agent creation | `gateway/run.py:8035–8058` | Yes |
| Gateway HERMES_HOME = /home/ubuntu/.hermes | `/proc/532363/environ` | Yes |
| Gateway process owner = ubuntu | `ps aux` / `/proc/532363` | Yes |
| Memory dir + files owned by ubuntu (600/700) | `ls -la` stat | Yes |
| MemoryStore() construction + load_from_disk() work | Live read-only test | Yes (11 mem + 12 user entries) |
| Holographic fact_store operational (101 facts) | `fact_store` diagnostics | Yes (from Phase 1 report) |
| BuiltinMemoryProvider.get_tool_schemas() returns [] | `builtin_memory_provider.py:84–91` | Yes (from Phase 1 report) |
| No integration test for _memory_store creation + invoke_tool | Test search | Yes (gap identified) |
| Exact exception at 12:41:54 | — | **No** — silently swallowed, not logged |
