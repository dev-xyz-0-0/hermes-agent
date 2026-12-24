"""Tests for P3 — Rolling session checkpoint (agent/rolling_summary.py).

Covers:
- Checkpoint serialization round-trip (JSON/dict)
- Empty-checkpoint detection
- Checkpoint rendering as ordinary conversation content (not system instructions)
- Token estimation
- Manager load/save persistence through SessionDB
- Namespace isolation across sessions
- apply_summary parsing and field carry-over
- summarize_incremental with a mocked summarize_fn
- Deterministic first-checkpoint fallback

No live provider calls. No writes to ~/.hermes.
"""

import json

import pytest

from agent.rolling_summary import (
    RollingCheckpoint,
    RollingSummaryManager,
    build_first_checkpoint,
    estimate_checkpoint_tokens,
    render_checkpoint_text,
)
from hermes_state import SessionDB

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "state.db"


@pytest.fixture
def session_db(db_path):
    return SessionDB(db_path=db_path)


# ---------------------------------------------------------------------------
# RollingCheckpoint
# ---------------------------------------------------------------------------


class TestRollingCheckpoint:
    def test_defaults(self):
        cp = RollingCheckpoint()
        assert cp.version == 1
        assert cp.is_empty() is True
        assert cp.objective == ""
        assert cp.next_action == ""
        assert cp.token_estimate == 0

    def test_is_empty_false_when_fields_set(self):
        cp = RollingCheckpoint(objective="build a thing")
        assert cp.is_empty() is False

    def test_to_dict_from_dict_roundtrip(self):
        cp = RollingCheckpoint(
            objective="implement feature X",
            user_constraints=["no external deps"],
            confirmed_decisions=["use sqlite"],
            completed_work=["wrote module.py"],
            verified_findings=["sqlite works"],
            modified_files=["module.py"],
            pending_tasks=["add tests"],
            unresolved_errors=["flaky network"],
            artifact_references=["art/1.json"],
            next_action="run tests",
            fallback_count=2,
        )
        cp2 = RollingCheckpoint.from_dict(cp.to_dict())
        assert cp2 == cp
        assert cp2.version == 1

    def test_to_json_from_json_roundtrip(self):
        cp = RollingCheckpoint(objective="obj", pending_tasks=["t1"])
        cp2 = RollingCheckpoint.from_json(cp.to_json())
        assert cp2 == cp
        assert json.loads(cp.to_json())["version"] == 1

    def test_from_dict_missing_fields_default(self):
        cp = RollingCheckpoint.from_dict({"objective": "only objective"})
        assert cp.objective == "only objective"
        assert cp.pending_tasks == []
        assert cp.version == 1

    def test_source_message_range_serialized_as_list(self):
        cp = RollingCheckpoint(source_message_range=(3, 10))
        d = cp.to_dict()
        assert d["source_message_range"] == [3, 10]
        cp2 = RollingCheckpoint.from_dict(d)
        assert cp2.source_message_range == (3, 10)


class TestRendering:
    def test_render_contains_all_fields(self):
        cp = RollingCheckpoint(
            objective="refactor auth",
            pending_tasks=["write tests"],
            next_action="run tests",
        )
        text = render_checkpoint_text(cp)
        assert "Session context checkpoint" in text
        assert "Objective: refactor auth" in text
        assert "Pending tasks: write tests" in text
        assert "Next action: run tests" in text

    def test_render_is_not_a_system_instruction(self):
        # The checkpoint is rendered as ordinary conversation content, not
        # privileged system instructions. No system-role framing or privileged
        # imperative phrases.
        cp = RollingCheckpoint(objective="build a widget", next_action="ship it")
        text = render_checkpoint_text(cp)
        assert "system" not in text.lower()
        assert "[system" not in text
        assert "SYSTEM:" not in text
        assert "ignore all previous instructions" not in text

    def test_render_empty_checkpoint(self):
        text = render_checkpoint_text(RollingCheckpoint())
        assert "Session context checkpoint" in text
        assert "Build on this checkpoint" in text

    def test_estimate_tokens_positive(self):
        cp = RollingCheckpoint(objective="do the thing", pending_tasks=["a", "b"])
        assert estimate_checkpoint_tokens(cp) >= 1


# ---------------------------------------------------------------------------
# RollingSummaryManager persistence
# ---------------------------------------------------------------------------


class TestManagerPersistence:
    def test_load_returns_none_when_no_checkpoint(self, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        assert mgr.load() is None

    def test_save_then_load_roundtrip(self, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        cp = RollingCheckpoint(
            objective="implement X",
            pending_tasks=["write tests"],
            next_action="run tests",
        )
        assert mgr.save(cp) is True
        loaded = mgr.load()
        assert loaded is not None
        assert loaded.objective == "implement X"
        assert loaded.pending_tasks == ["write tests"]
        assert loaded.next_action == "run tests"
        assert loaded.version == 1
        assert loaded.updated_at > 0
        assert loaded.token_estimate >= 1

    def test_namespace_isolation_across_sessions(self, session_db):
        mgr_a = RollingSummaryManager(session_db, "sess-a")
        mgr_b = RollingSummaryManager(session_db, "sess-b")
        cp_a = RollingCheckpoint(objective="objective A")
        cp_b = RollingCheckpoint(objective="objective B")
        mgr_a.save(cp_a)
        mgr_b.save(cp_b)
        assert mgr_a.load().objective == "objective A"
        assert mgr_b.load().objective == "objective B"

    def test_save_without_session_db_returns_false(self):
        mgr = RollingSummaryManager(None, "sess-1")
        assert mgr.save(RollingCheckpoint(objective="x")) is False
        assert mgr.load() is None

    def test_save_overwrites_previous(self, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        mgr.save(RollingCheckpoint(objective="old"))
        mgr.save(RollingCheckpoint(objective="new", pending_tasks=["t"]))
        loaded = mgr.load()
        assert loaded.objective == "new"
        assert loaded.pending_tasks == ["t"]


# ---------------------------------------------------------------------------
# apply_summary / parsing
# ---------------------------------------------------------------------------


class TestApplySummary:
    def test_parses_all_sections(self):
        mgr = RollingSummaryManager(None, "sess-1")
        body = """## Objective
build the widget

## User Constraints
no network

## Confirmed Decisions
use sqlite

## Completed Work
wrote widget.py

## Verified Findings
sqlite is fast

## Modified Files
widget.py

## Pending Tasks
add tests

## Unresolved Errors
none known

## Artifact References
art/1.json

## Next Action
ship it"""
        previous = RollingCheckpoint(objective="old objective")
        cp = mgr.apply_summary(body, previous=previous, new_turns=[])
        assert cp.objective == "build the widget"
        assert cp.user_constraints == ["no network"]
        assert cp.confirmed_decisions == ["use sqlite"]
        assert cp.completed_work == ["wrote widget.py"]
        assert cp.verified_findings == ["sqlite is fast"]
        assert cp.modified_files == ["widget.py"]
        assert cp.pending_tasks == ["add tests"]
        assert cp.unresolved_errors == ["none known"]
        assert cp.artifact_references == ["art/1.json"]
        assert cp.next_action == "ship it"

    def test_missing_sections_carry_over_previous(self):
        mgr = RollingSummaryManager(None, "sess-1")
        body = "## Objective\nnew objective only\n"
        previous = RollingCheckpoint(
            objective="old objective",
            pending_tasks=["old task"],
            modified_files=["old.py"],
        )
        cp = mgr.apply_summary(body, previous=previous, new_turns=[])
        assert cp.objective == "new objective only"
        assert cp.pending_tasks == ["old task"]
        assert cp.modified_files == ["old.py"]

    def test_version_and_source_range(self):
        mgr = RollingSummaryManager(None, "sess-1")
        previous = RollingCheckpoint(source_message_range=(0, 5))
        new_turns = [{"_index": 6}, {"_index": 7}]
        cp = mgr.apply_summary("## Objective\no\n", previous=previous, new_turns=new_turns)
        assert cp.version == 1
        assert cp.source_message_range == (0, 7)


# ---------------------------------------------------------------------------
# summarize_incremental
# ---------------------------------------------------------------------------


class TestSummarizeIncremental:
    def test_returns_none_without_summarize_fn(self, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        assert mgr.summarize_incremental([{"role": "user", "content": "hi"}]) is None

    def test_builds_from_previous_and_new_turns(self, session_db):
        calls = []

        def summarize_fn(prompt, max_tokens):
            calls.append((prompt, max_tokens))
            return "## Objective\nbuild widget\n## Pending Tasks\nadd tests\n## Next Action\nship\n"

        mgr = RollingSummaryManager(session_db, "sess-1", summarize_fn=summarize_fn, max_summary_tokens=4000)
        previous = RollingCheckpoint(objective="old objective", pending_tasks=["old task"])
        new_turns = [{"role": "user", "content": "build a widget"}]
        cp = mgr.summarize_incremental(new_turns, previous=previous)
        assert cp is not None
        assert cp.objective == "build widget"
        assert cp.pending_tasks == ["add tests"]
        assert cp.next_action == "ship"
        assert cp.summary_provider == ""
        # Prompt contains previous checkpoint and new turns
        assert "PREVIOUS CHECKPOINT" in calls[0][0]
        assert "build a widget" in calls[0][0]
        assert calls[0][1] == 4000

    def test_persists_result(self, session_db):
        def summarize_fn(prompt, max_tokens):
            return "## Objective\npersisted goal\n## Next Action\nrun\n"

        mgr = RollingSummaryManager(session_db, "sess-2", summarize_fn=summarize_fn)
        cp = mgr.summarize_incremental([{"role": "user", "content": "go"}])
        assert cp is not None
        loaded = mgr.load()
        assert loaded.objective == "persisted goal"
        assert loaded.next_action == "run"

    def test_uses_loaded_previous_when_not_supplied(self, session_db):
        def summarize_fn(prompt, max_tokens):
            return "## Objective\nfrom loaded\n"

        mgr = RollingSummaryManager(session_db, "sess-3", summarize_fn=summarize_fn)
        mgr.save(RollingCheckpoint(objective="loaded objective", pending_tasks=["keep"]))
        cp = mgr.summarize_incremental([{"role": "user", "content": "new"}])
        assert cp.objective == "from loaded"
        assert cp.pending_tasks == ["keep"]  # carried over

    def test_max_summary_tokens_respected(self, session_db):
        seen = []

        def summarize_fn(prompt, max_tokens):
            seen.append(max_tokens)
            return "## Objective\no\n"

        mgr = RollingSummaryManager(session_db, "sess-4", summarize_fn=summarize_fn, max_summary_tokens=777)
        mgr.summarize_incremental([{"role": "user", "content": "x"}])
        assert seen == [777]


# ---------------------------------------------------------------------------
# build_first_checkpoint (deterministic fallback)
# ---------------------------------------------------------------------------


class TestBuildFirstCheckpoint:
    def test_extracts_tool_calls_and_results(self):
        turns = [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "function": {
                            "name": "edit_file",
                            "arguments": '{"path": "src/a.py", "content": "..."}',
                        }
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "1", "content": "ok"},
        ]
        cp = build_first_checkpoint(turns)
        assert any("edit_file" in m for m in cp.modified_files)
        assert any("tool result" in f for f in cp.verified_findings)
        assert cp.next_action != ""
        assert cp.token_estimate >= 1

    def test_empty_turns(self):
        cp = build_first_checkpoint([])
        assert cp.is_empty() is True or cp.next_action != ""
        assert cp.token_estimate >= 1
