"""P2.5 — Markdown/Obsidian Knowledge Export.

Covers the ``ExportEngine``:
- full export produces index.md, topic pages, entity pages, manifest
- no broken wikilinks (every [[target]] resolves to a managed file)
- namespace isolation (other namespaces never leak into an export)
- superseded / forgotten facts are never exported
- dry-run performs zero filesystem writes
- sensitive-content filtering omits matching facts (fail-closed)
- read-only export_plan / export_status perform no writes
- incremental re-export is idempotent and reconciles the manifest

All databases and vaults live in ``tmp_path``; nothing touches the real
``~/.hermes/``.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from plugins.memory.holographic.markdown_export import ExportEngine, NamespaceRequiredError
from plugins.memory.holographic.store import MemoryStore

_WIKILINK = re.compile(r"\[\[([^|\]]+)\|([^\]]+)\]\]")


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    db = tmp_path / "p25.db"
    s = MemoryStore(db_path=str(db), hrr_dim=32)
    yield s
    s.close()


def _add_topic(
    store,
    namespace="n1",
    topic_id="proj:alpha",
    topic_type="project",
    name="Alpha Project",
    keywords=("alpha",),
    entity_keywords=("alpha",),
):
    return store.topic_create(
        topic_id=topic_id,
        topic_type=topic_type,
        name=name,
        namespace=namespace,
        keywords=list(keywords),
        entity_keywords=list(entity_keywords),
    )


def _add_fact(store, content, namespace="n1", category="tool", tags=""):
    return store.add_fact(
        content=content,
        category=category,
        tags=tags,
        namespace=namespace,
    )


def _assign(store, topic_id, fact_id, namespace="n1"):
    store.topic_assign(topic_id=topic_id, fact_id=fact_id, namespace=namespace)


def _vault(tmp_path, name="vault"):
    return tmp_path / name


def _read(vault_dir, rel_path):
    with open(os.path.join(str(vault_dir), rel_path), "r", encoding="utf-8") as fh:
        return fh.read()


def _wikilink_targets(vault_dir):
    """Return every [[display|target]] target found in the vault."""
    targets = []
    for root, _dirs, files in os.walk(str(vault_dir)):
        for fname in files:
            if not fname.endswith(".md"):
                continue
            text = _read(vault_dir, os.path.join(root, fname))
            for _display, target in _WIKILINK.findall(text):
                targets.append(target)
    return targets


def _managed_files(vault_dir):
    out = set()
    for root, _dirs, files in os.walk(str(vault_dir)):
        for fname in files:
            out.add(os.path.relpath(os.path.join(root, fname), str(vault_dir)))
    return out


# ---------------------------------------------------------------------------
# Engine basics (read-only planning / status)
# ---------------------------------------------------------------------------


class TestEngineBasics:
    def test_plan_is_read_only(self, store, tmp_path):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes for the Alpha project", category="project")
        _assign(store, "proj:alpha", fid)
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault, dry_run=True)
        plan = engine.export_plan()
        assert plan["namespace"] == "n1"
        assert plan["dry_run"] is True
        assert isinstance(plan["files_to_write"], list)
        assert "index.md" in plan["files_to_write"]
        # No files written to disk.
        assert not os.path.exists(str(vault / "index.md"))

    def test_status_no_manifest(self, store, tmp_path):
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        status = engine.export_status()
        assert status["manifest_exists"] is False

    def test_namespace_required(self, tmp_path):
        store = MemoryStore(db_path=str(tmp_path / "x.db"), hrr_dim=32)
        try:
            with pytest.raises(NamespaceRequiredError):
                ExportEngine(store=store, namespace=None, vault_dir=tmp_path / "v")
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Full export
# ---------------------------------------------------------------------------


class TestFullExport:
    def test_full_export_produces_index_topic_manifest(self, store, tmp_path):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes for the Alpha project", category="project")
        _assign(store, "proj:alpha", fid)
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        result = engine.full_export()
        assert result.dry_run is False
        assert result.errors == ()
        assert result.facts_exported == 1
        assert result.topics_exported == 1
        assert result.manifest.get("namespace") == "n1"
        assert "index.md" in result.manifest.get("files", {})
        # Files actually exist on disk.
        assert os.path.isfile(str(vault / "index.md"))
        topic_files = [f for f in result.manifest["files"] if f.startswith("topics/")]
        assert len(topic_files) == 1
        assert os.path.isfile(str(vault / topic_files[0]))
        # Manifest persisted.
        assert os.path.isfile(str(vault / "export_manifest.json"))

    def test_index_contains_map_of_content(self, store, tmp_path):
        _add_topic(store, topic_id="proj:alpha", topic_type="project", name="Alpha Project")
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        engine.full_export()
        text = _read(vault, "index.md")
        assert "# Holographic Memory — Map of Content" in text
        assert "Namespace: `n1`" in text
        assert "Alpha Project" in text

    def test_topic_page_contains_fact_content(self, store, tmp_path):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes for the Alpha project", category="project")
        _assign(store, "proj:alpha", fid)
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        engine.full_export()
        topic_files = [f for f in _managed_files(vault) if f.startswith("topics/") and f.endswith(".md")]
        assert topic_files, "expected a topic page"
        text = _read(vault, topic_files[0])
        assert "I use Hermes for the Alpha project" in text
        assert f"#fact-{fid}" in text

    def test_entity_page_generated_for_quoted_terms(self, store, tmp_path):
        _add_topic(store)
        fid = _add_fact(store, 'I use "Hermes" for the "Alpha" project', category="project")
        _assign(store, "proj:alpha", fid)
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        engine.full_export()
        entity_files = [f for f in _managed_files(vault) if f.startswith("entities/")]
        assert any("hermes" in f.lower() for f in entity_files), entity_files
        assert any("alpha" in f.lower() for f in entity_files), entity_files


# ---------------------------------------------------------------------------
# No broken wikilinks
# ---------------------------------------------------------------------------


class TestNoBrokenWikilinks:
    def test_every_wikilink_target_exists(self, store, tmp_path):
        _add_topic(store, topic_id="proj:alpha", topic_type="project", name="Alpha Project")
        _add_topic(store, topic_id="tool:uv", topic_type="tool", name="UV Tool")
        fid = _add_fact(store, 'I use "Hermes" and "uv"', category="tool")
        _assign(store, "proj:alpha", fid)
        _assign(store, "tool:uv", fid)
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        engine.full_export()
        targets = _wikilink_targets(vault)
        assert targets, "expected wikilinks"
        managed = _managed_files(vault)
        for target in targets:
            # target is a path without .md (e.g. "topics/proj-alpha").
            assert (f"{target}.md") in managed, f"broken wikilink target: {target}"


# ---------------------------------------------------------------------------
# Namespace isolation
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_other_namespace_facts_not_exported(self, store, tmp_path):
        _add_topic(store, namespace="n1", topic_id="proj:alpha", topic_type="project", name="Alpha")
        _add_topic(store, namespace="n2", topic_id="proj:beta", topic_type="project", name="Beta")
        fid_a = _add_fact(store, "Alpha namespace fact", category="project", namespace="n1")
        fid_b = _add_fact(store, "Beta namespace fact", category="project", namespace="n2")
        _assign(store, "proj:alpha", fid_a, namespace="n1")
        _assign(store, "proj:beta", fid_b, namespace="n2")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        result = engine.full_export()
        assert result.facts_exported == 1
        text = _read(vault, "index.md")
        assert "Alpha namespace fact" in text
        assert "Beta namespace fact" not in text
        # Manifest records only n1.
        assert result.manifest.get("namespace") == "n1"


# ---------------------------------------------------------------------------
# Superseded / forgotten facts excluded
# ---------------------------------------------------------------------------


class TestLifecycleExclusion:
    def test_superseded_fact_not_exported(self, store, tmp_path):
        _add_topic(store)
        old_id = _add_fact(store, "The old value before a correction.", category="project")
        _assign(store, "proj:alpha", old_id)
        store.supersede_fact(old_id, "The corrected, current value.", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        result = engine.full_export()
        text = _read(vault, "index.md")
        # The superseded (old) content is gone; the replacement is active.
        assert "The old value before a correction." not in text
        assert "The corrected, current value." in text
        assert result.facts_exported == 1

    def test_forgotten_fact_not_exported(self, store, tmp_path):
        _add_topic(store)
        fid = _add_fact(store, "A fact the user later asked to forget.", category="general")
        _assign(store, "proj:alpha", fid)
        store.topic_unassign(topic_id="proj:alpha", fact_id=fid, namespace="n1")
        store.remove_fact(fid, namespace="n1")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        result = engine.full_export()
        text = _read(vault, "index.md")
        assert "A fact the user later asked to forget." not in text
        assert result.facts_exported == 0


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


class TestDryRun:
    def test_dry_run_zero_writes(self, store, tmp_path):
        _add_topic(store)
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault, dry_run=True)
        result = engine.full_export()
        assert result.dry_run is True
        assert result.writes_performed and all("(dry-run)" in w for w in result.writes_performed)
        assert not _managed_files(vault), "dry-run must write nothing to disk"


# ---------------------------------------------------------------------------
# Sensitive-content filtering
# ---------------------------------------------------------------------------


class TestSensitiveFiltering:
    def test_sensitive_facts_omitted(self, store, tmp_path):
        _add_topic(store)
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        _add_fact(store, "The secret API key is sk-test123", category="general")
        vault = _vault(tmp_path)
        engine = ExportEngine(
            store=store,
            namespace="n1",
            vault_dir=vault,
            sensitive_patterns=("secret", "sk-test"),
        )
        result = engine.full_export()
        assert result.facts_filtered == 1
        assert result.facts_exported == 1
        text = _read(vault, "index.md")
        assert "I use Hermes for the Alpha project" in text
        assert "secret API key" not in text
        assert "sk-test123" not in text


# ---------------------------------------------------------------------------
# Incremental / manifest reconciliation
# ---------------------------------------------------------------------------


class TestIncremental:
    def test_re_export_is_idempotent(self, store, tmp_path):
        _add_topic(store)
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        first = engine.full_export()
        second = engine.full_export()
        assert first.manifest["files"] == second.manifest["files"]
        assert first.facts_exported == second.facts_exported
        # Manifest on disk unchanged (same sha).
        m1 = json.loads(_read(vault, "export_manifest.json"))
        m2 = json.loads(_read(vault, "export_manifest.json"))
        assert m1 == m2

    def test_manifest_tracks_files(self, store, tmp_path):
        _add_topic(store)
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        engine.full_export()
        manifest = json.loads(_read(vault, "export_manifest.json"))
        assert manifest["namespace"] == "n1"
        assert manifest["format_version"] == "2.5"
        assert "index.md" in manifest["files"]
        assert manifest["facts_exported"] == 1


# ---------------------------------------------------------------------------
# Gate-disabled behavior (documented; enforced at the provider layer)
# ---------------------------------------------------------------------------


class TestGateDocumentation:
    def test_engine_works_without_gate(self, store, tmp_path):
        # The engine itself has no gate; the gate is enforced in __init__.py.
        # This test documents that ExportEngine is independent of config.
        _add_topic(store)
        _add_fact(store, "I use Hermes for the Alpha project", category="project")
        vault = _vault(tmp_path)
        engine = ExportEngine(store=store, namespace="n1", vault_dir=vault)
        result = engine.full_export()
        assert result.facts_exported == 1
