# Offline validation

Base revision `2cd6e57`. Each run used a temporary HOME and HERMES_HOME. The repository excludes external integration tests by default. HTTP and HTTPS proxies pointed to a closed loopback port. The gateway and full suites used local asyncio sockets.

## Incident replay

With the final P0.7 tests copied into a clean archive of the base revision, both incident assertions failed. The unknown primary error made one call with an available backup. The no-route case left the primary and fence at `running` and `active`. The same tests passed on the working tree with two calls and one committed handoff in the first case, and `failed` for both fields in the second.

## Results

| Scope | Result |
| --- | --- |
| P0.7 and context compressor | 92 passed |
| Compression, context budget, recovery, auxiliary client and trajectory compressor | 480 passed |
| Agent loop and gateway | 3,433 passed, 26 skipped |
| Initial repository suite before follow-up | 11,994 passed, 109 skipped, 1 expected failure, 9 failed |
| Previously failing cases after fixes | 9 passed |
| Seven affected modules including two new cases | 275 passed |
| Terminal requirements with an inherited Modal backend | 11 passed |
| Final full repository suite | 12,005 passed, 109 skipped, 1 expected failure, 0 failed |
| Ruff on modified Python files | Passed |
| Git whitespace check | Passed |

The scopes overlap. Counts should not be added. The targeted runs cover status precedence, log sanitization and exception identity, missing and repeated credentials, selection of an independent provider, a blocked late worker, cancellation during assembly, supersession, failed validation, a complete request estimate, cooldown, overflow and quota fallback ownership.

## Reproduction commands

Run from the project root using the project virtual environment in an offline test environment with local sockets.

```bash
source venv/bin/activate
export HOME="$(mktemp -d)" HERMES_HOME="$(mktemp -d)" TERMINAL_ENV=local
export HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 ALL_PROXY=http://127.0.0.1:1 NO_PROXY=localhost,127.0.0.1
python -m pytest -q -n0 tests/agent/test_p07_compression_recovery.py tests/agent/test_context_compressor.py
python -m pytest -q -n0 tests/agent/test_*auxiliary*.py tests/agent/test_*compres*.py tests/run_agent/test_*compres*.py tests/run_agent/test_p0{5,6}*.py tests/test_trajectory_compressor*.py
python -m pytest -q -n4 --dist=loadfile --basetemp="$(mktemp -d)" tests/run_agent/ tests/gateway/
python -m pytest -q -n4 --dist=loadfile --basetemp="$(mktemp -d)" tests/
python -m pytest -q -n0 tests/tools/test_{transcription,transcription_tools,tirith_security,write_deny,file_write_safety}.py tests/hermes_cli/test_{gateway_service,models}.py
TERMINAL_ENV=modal python -m pytest -q -n0 tests/tools/test_terminal_tool_requirements.py tests/tools/test_terminal_requirements.py
ruff check agent/{context_compressor,auxiliary_client}.py tests/agent/test_{p07_compression_recovery,context_compressor}.py hermes_constants.py tools/file_operations.py tests/tools/{conftest,test_transcription,test_transcription_tools,test_tirith_security,test_write_deny,test_terminal_tool_requirements}.py tests/hermes_cli/test_{gateway_service,models}.py
git diff --check
```

## Baseline comparison

The initial full suite exited with status 1. All nine failing test IDs also failed when run separately on an unmodified archive of `2cd6e57`. The failure sets matched exactly.

| Baseline issue | Cases | Files |
| --- | ---: | --- |
| Missing optional `faster_whisper` module | 5 | `tests/tools/test_transcription.py`, `tests/tools/test_transcription_tools.py` |
| Temporary home differs from the account's home | 3 | `tests/tools/test_tirith_security.py`, `tests/tools/test_write_deny.py`, `tests/hermes_cli/test_gateway_service.py` |
| Bare Claude model name differs from expected OpenRouter slug | 1 | `tests/hermes_cli/test_models.py` |

The 37 new P0.7 cases passed. No failures appeared in the compression, auxiliary, agent loop or gateway runs. This comparison covers the observed failures only. No production transcript or live provider was used.
