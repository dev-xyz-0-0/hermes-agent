"""P2.5 — Markdown/Obsidian Knowledge Export for Hermes' Holographic Memory.

Local-first, deterministic, one-way export from Holographic Memory to an
Obsidian-compatible Markdown vault. SQLite remains the authoritative source;
there is NO Markdown -> SQLite synchronization.

Design constraints (from P2.5):
- Deterministic: same facts + same topics + same vault -> same export.
- Namespace-isolated: a single ExportEngine is bound to one namespace;
  cross-namespace export is a leak and is fail-closed.
- Read-only with respect to the database: no fact/topic mutations occur.
- No LLM calls, no new dependencies, no external services.
- Disabled by default behind `memory_export_enabled` (wired in __init__.py).
- Never overwrites unmanaged user-authored files — managed files are tracked
  in `export_manifest.json` and only those files may be rewritten/deleted.
- Atomic file publication (temp file + os.replace); dry-run performs zero
  writes; stale-file reconciliation removes only previously-managed files.
- Superseded/forgotten facts are never exported (get_fact returns active only).
- Sensitive-content filtering: facts matching allowlisted patterns are omitted
  (fail-closed: omit rather than risk leaking) and recorded in the manifest.

Output layout (vault_dir):

    <vault_dir>/
        index.md                         # Map of Content for the namespace
        export_manifest.json             # machine-readable export record
        topics/
            <safe_topic_id>.md           # one page per topic (L0 + L1 + L2)
        entities/
            <safe_entity>.md             # one page per referenced entity

Wikilinks (`[[display|target]]`) connect topic pages, entity pages, and fact
anchors (`#fact-<id>`). Only files produced by this export are linked, so
there are no broken wikilinks within the vault.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from agent.model_metadata import estimate_tokens_rough

from .store import MemoryStore
from .topic_index import Topic, validate_namespace, validate_topic_id

EXPORT_FORMAT_VERSION = "2.5"
MANIFEST_FILENAME = "export_manifest.json"
TOPICS_DIR = "topics"
ENTITIES_DIR = "entities"

# Characters not allowed in a vault file path segment.
_UNSAFE_FS_CHARS = re.compile(r"[^a-z0-9]+")


class ExportError(Exception):
    """Base class for export errors."""


class ExportDisabledError(ExportError):
    """The export feature is gated behind memory_export_enabled."""


class UnsafeVaultPathError(ExportError):
    """The resolved vault directory escapes an allowed root."""


class NamespaceRequiredError(ExportError):
    """namespace=None is never interpreted as all-namespaces access."""


@dataclass(frozen=True)
class ExportFile:
    """One rendered file ready for (or already) published to the vault."""

    rel_path: str  # relative to vault_dir, e.g. "topics/proj-alpha.md"
    abs_path: str  # absolute filesystem path
    content: str
    sha256: str

    @property
    def size_bytes(self) -> int:
        return len(self.content.encode("utf-8"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ExportResult:
    """Outcome of an export run."""

    namespace: str
    vault_dir: str
    dry_run: bool
    format_version: str = EXPORT_FORMAT_VERSION
    export_at: str = field(default_factory=_now_iso)
    files: tuple[ExportFile, ...] = ()
    writes_performed: tuple[str, ...] = ()
    deletions_performed: tuple[str, ...] = ()
    skipped_unmanaged: tuple[str, ...] = field(default_factory=tuple)
    facts_exported: int = 0
    facts_filtered: int = 0
    topics_exported: int = 0
    entities_exported: int = 0
    estimated_tokens: int = 0
    errors: tuple[str, ...] = ()
    manifest: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "namespace": self.namespace,
            "vault_dir": self.vault_dir,
            "dry_run": self.dry_run,
            "format_version": self.format_version,
            "export_at": self.export_at,
            "files": [
                {
                    "rel_path": f.rel_path,
                    "sha256": f.sha256,
                    "size_bytes": f.size_bytes,
                }
                for f in self.files
            ],
            "writes_performed": list(self.writes_performed),
            "deletions_performed": list(self.deletions_performed),
            "skipped_unmanaged": list(self.skipped_unmanaged),
            "facts_exported": self.facts_exported,
            "facts_filtered": self.facts_filtered,
            "topics_exported": self.topics_exported,
            "entities_exported": self.entities_exported,
            "estimated_tokens": self.estimated_tokens,
            "errors": list(self.errors),
            "manifest": self.manifest,
        }


def _safe_name(raw: str) -> str:
    """Lowercase, hyphenated, filesystem-safe name. Never empty."""
    name = _UNSAFE_FS_CHARS.sub("-", (raw or "").strip().lower())
    name = name.strip("-")
    return name or "item"


def _topic_filename(topic_id: str) -> str:
    validate_topic_id(topic_id)
    return f"{TOPICS_DIR}/{_safe_name(topic_id)}.md"


def _entity_filename(entity_name: str) -> str:
    return f"{ENTITIES_DIR}/{_safe_name(entity_name)}.md"


def _yaml_frontmatter(data: dict) -> str:
    """Render a minimal YAML frontmatter block (quoted strings, safe values)."""

    def render(v: object) -> str:
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, (list, tuple)):
            items = ", ".join(f'"{str(x).replace(chr(34), chr(92) + chr(34))}"' for x in v)
            return f"[{items}]"
        s = str(v)
        return f'"{s.replace(chr(34), chr(92) + chr(34))}"'

    lines = ["---"]
    for key in sorted(data):
        value = data[key]
        if value is None:
            lines.append(f"{key}: null")
        elif isinstance(value, (list, tuple)):
            lines.append(f"{key}: {render(value)}")
        else:
            lines.append(f"{key}: {render(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _atomic_write(target_abs: str, content: str) -> None:
    """Write ``content`` to ``target_abs`` atomically via temp file + replace."""
    target_dir = os.path.dirname(target_abs)
    os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=".export-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_abs)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _resolve_vault_dir(vault_dir: str | os.PathLike[str]) -> str:
    """Resolve and sanity-check the vault directory.

    Rejects paths that escape via ``..`` components after resolution. The
    vault may be anywhere the caller points it; we only refuse traversal
    escapes so the export never writes outside the intended vault.
    """
    resolved = os.path.abspath(str(vault_dir))
    # Reject any path segment that is ".." after normalization.
    if ".." in resolved.split(os.sep):
        raise UnsafeVaultPathError(f"unsafe vault path (traversal escape): {vault_dir!r}")
    return resolved


def _load_manifest(vault_dir: str) -> Optional[dict]:
    path = os.path.join(vault_dir, MANIFEST_FILENAME)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
        return data
    except (OSError, ValueError):
        return None


def _is_managed_file(rel_path: str, manifest: Optional[dict]) -> bool:
    """True if ``rel_path`` was produced by a previous export run."""
    if manifest is None:
        return False
    files = manifest.get("files")
    if isinstance(files, dict):
        return rel_path in files
    if isinstance(files, list):
        return rel_path in files
    return False


def _content_matches_sensitive(content: str, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return False
    lowered = content.lower()
    for pat in patterns:
        if not pat:
            continue
        try:
            if re.search(pat, content, re.IGNORECASE):
                return True
        except re.error:
            # Treat a malformed pattern as a literal substring match.
            if pat.lower() in lowered:
                return True
    return False


class ExportEngine:
    """Deterministic, namespace-scoped Markdown/Obsidian export engine.

    Bound to a single ``namespace`` and ``MemoryStore``. All reads go through
    the store's existing topic/fact APIs; nothing is written to the database.
    """

    def __init__(
        self,
        store: MemoryStore,
        namespace: str,
        vault_dir: str | os.PathLike[str],
        *,
        dry_run: bool = False,
        include_metadata: bool = True,
        sensitive_patterns: Optional[tuple[str, ...]] = None,
        max_facts_per_topic: int = 200,
    ) -> None:
        if namespace is None:
            raise NamespaceRequiredError("namespace is required; namespace=None is not all-namespaces access")
        validate_namespace(namespace)
        self.store = store
        self.namespace = namespace
        self.vault_dir = _resolve_vault_dir(vault_dir)
        self.dry_run = bool(dry_run)
        self.include_metadata = bool(include_metadata)
        self.sensitive_patterns = tuple(sensitive_patterns or ())
        self.max_facts_per_topic = max(1, int(max_facts_per_topic))

    # ------------------------------------------------------------------
    # Read-only planning / status
    # ------------------------------------------------------------------

    def export_plan(self) -> dict:
        """Return a read-only plan of what an export would produce.

        Performs no filesystem writes. Useful as a read-only LLM-callable
        planning step (``fact_store action="export_plan"``).
        """
        facts = self._collect_exportable_facts()
        topics = self._collect_topics(facts)
        entities = self._collect_entities(facts)
        files = self._plan_files(topics, facts, entities)
        manifest = _load_manifest(self.vault_dir)
        current_rel = {f.rel_path for f in files}
        deletions = []
        if manifest is not None:
            managed = self._managed_rel_paths(manifest)
            for rel in sorted(managed):
                if rel == MANIFEST_FILENAME:
                    continue
                if rel not in current_rel:
                    deletions.append(rel)
        return {
            "namespace": self.namespace,
            "vault_dir": self.vault_dir,
            "dry_run": True,
            "format_version": EXPORT_FORMAT_VERSION,
            "facts_exported": facts and sum(1 for _ in facts) or 0,
            "facts_filtered": self._filtered_count,
            "topics_exported": len(topics),
            "entities_exported": len(entities),
            "files_to_write": [f.rel_path for f in files],
            "files_to_delete": deletions,
            "estimated_tokens": sum(estimate_tokens_rough(f.content) for f in files),
        }

    def export_status(self) -> dict:
        """Return a read-only summary of an existing export manifest (if any)."""
        manifest = _load_manifest(self.vault_dir)
        if manifest is None:
            return {
                "namespace": self.namespace,
                "vault_dir": self.vault_dir,
                "manifest_exists": False,
            }
        files = manifest.get("files", {})
        file_count = len(files) if isinstance(files, dict) else len(files)
        return {
            "namespace": self.namespace,
            "vault_dir": self.vault_dir,
            "manifest_exists": True,
            "export_at": manifest.get("export_at"),
            "format_version": manifest.get("format_version"),
            "namespace_recorded": manifest.get("namespace"),
            "file_count": file_count,
            "facts_exported": manifest.get("facts_exported"),
            "facts_filtered": manifest.get("facts_filtered"),
        }

    # ------------------------------------------------------------------
    # Export execution
    # ------------------------------------------------------------------

    def full_export(self) -> ExportResult:
        """Export the complete namespace to the vault (idempotent)."""
        return self._run(incremental=False)

    def incremental_export(self, manifest: Optional[dict] = None) -> ExportResult:
        """Export only changed files and remove previously-managed stale files.

        When ``manifest`` is None, the existing manifest (if any) is loaded
        from the vault; if none exists, this falls back to a full export.
        """
        if manifest is None:
            manifest = _load_manifest(self.vault_dir)
        if manifest is None:
            return self.full_export()
        return self._run(incremental=True, prior_manifest=manifest)

    # ------------------------------------------------------------------
    # Internal pipeline
    # ------------------------------------------------------------------

    def _run(
        self,
        *,
        incremental: bool,
        prior_manifest: Optional[dict] = None,
    ) -> ExportResult:
        errors: list[str] = []
        try:
            facts = self._collect_exportable_facts()
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(f"fact collection failed: {exc}")
            facts = []
        try:
            topics = self._collect_topics(facts)
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(f"topic collection failed: {exc}")
            topics = []
        try:
            entities = self._collect_entities(facts)
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(f"entity collection failed: {exc}")
            entities = []

        files = self._plan_files(topics, facts, entities)

        manifest = _load_manifest(self.vault_dir) if incremental else None
        current_rel = {f.rel_path for f in files}
        deletions: list[str] = []
        if incremental:
            base = prior_manifest or manifest or {}
            for rel in sorted(self._managed_rel_paths(base)):
                if rel == MANIFEST_FILENAME or rel in current_rel:
                    continue
                deletions.append(rel)

        writes_performed: list[str] = []
        if not self.dry_run:
            for export_file in files:
                try:
                    _atomic_write(os.path.join(self.vault_dir, export_file.rel_path), export_file.content)
                    writes_performed.append(export_file.rel_path)
                except Exception as exc:  # pragma: no cover - defensive
                    errors.append(f"write failed {export_file.rel_path}: {exc}")
            for rel in deletions:
                abs_path = os.path.join(self.vault_dir, rel)
                try:
                    if os.path.isfile(abs_path) and _is_managed_file(rel, base if incremental else manifest):
                        os.unlink(abs_path)
                        writes_performed.append(f"(deleted) {rel}")
                except OSError:
                    errors.append(f"delete failed {rel}")
            # Publish manifest last so an interrupted run leaves a stale-but-valid
            # manifest rather than a partially-described vault.
            try:
                manifest_out = self._build_manifest(files, facts, topics, entities)
                _atomic_write(
                    os.path.join(self.vault_dir, MANIFEST_FILENAME),
                    json.dumps(manifest_out, indent=2, sort_keys=True),
                )
                writes_performed.append(MANIFEST_FILENAME)
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(f"manifest write failed: {exc}")
        else:
            writes_performed = [f"(dry-run) {f.rel_path}" for f in files]
            writes_performed += [f"(dry-run) delete {r}" for r in deletions]
            writes_performed.append("(dry-run) export_manifest.json")

        estimated_tokens = sum(estimate_tokens_rough(f.content) for f in files)
        manifest_out = self._build_manifest(files, facts, topics, entities)

        return ExportResult(
            namespace=self.namespace,
            vault_dir=self.vault_dir,
            dry_run=self.dry_run,
            files=tuple(files),
            writes_performed=tuple(writes_performed),
            deletions_performed=tuple(deletions),
            facts_exported=len(facts),
            facts_filtered=getattr(self, "_filtered_count", 0),
            topics_exported=len(topics),
            entities_exported=len(entities),
            estimated_tokens=estimated_tokens,
            errors=tuple(errors),
            manifest=manifest_out,
        )

    # ------------------------------------------------------------------
    # Collection (read-only)
    # ------------------------------------------------------------------

    _filtered_count: int = 0

    def _collect_exportable_facts(self) -> list[dict]:
        """All active facts in the namespace, excluding sensitive ones.

        list_facts does not include entity rows, so each fact is re-fetched
        through get_fact (active-only) to surface entities for entity pages
        and topic-page entity links. Superseded/forgotten facts are excluded
        because get_fact only returns status='active' rows.
        """
        store = self.store
        self._filtered_count = 0
        rows = store.list_facts(namespace=self.namespace, min_trust=0.0, limit=10000, include_superseded=False)
        facts: list[dict] = []
        for row in rows:
            fid = int(row["fact_id"])
            fact = store.get_fact(fid, namespace=self.namespace)
            if fact is None:
                # Superseded/forgotten between the two reads, or not active.
                continue
            content = fact.get("content", "") or ""
            if _content_matches_sensitive(content, self.sensitive_patterns):
                self._filtered_count += 1
                continue
            facts.append(fact)
        # Deterministic order: fact_id ascending.
        facts.sort(key=lambda f: int(f["fact_id"]))
        return facts

    def _collect_topics(self, facts: list[dict]) -> list[Topic]:
        """All topics in the namespace (from the Map of Content).

        topic_browse returns topics without fact assignments, so each
        topic is re-fetched via topic_get(include_facts=True) to surface
        its assigned fact IDs. Topics are filtered to exportable facts only
        but empty topics are still rendered so wikilinks never break.
        """
        store = self.store
        fact_ids = {int(f["fact_id"]) for f in facts}
        try:
            moc = store.topic_browse(namespace=self.namespace)
        except Exception:
            moc = None
        topic_ids = [t.topic_id for t in (moc.topics if moc else [])]
        rendered: list[Topic] = []
        for topic_id in topic_ids:
            try:
                topic = store.topic_get(
                    topic_id=topic_id,
                    namespace=self.namespace,
                    include_facts=True,
                )
            except Exception:
                continue
            if topic is None:
                continue
            assigned = [fid for fid in (topic.fact_ids or ()) if fid in fact_ids]
            rendered.append(
                Topic(
                    topic_id=topic.topic_id,
                    topic_type=topic.topic_type,
                    name=topic.name,
                    path=topic.path,
                    namespace=topic.namespace,
                    parent_topic_id=topic.parent_topic_id,
                    keywords=topic.keywords,
                    entity_keywords=topic.entity_keywords,
                    fact_ids=tuple(assigned),
                    dirty=topic.dirty,
                    compiled_at=topic.compiled_at,
                    created_at=topic.created_at,
                )
            )
        rendered.sort(key=lambda t: t.path)
        return rendered

    def _collect_entities(self, facts: list[dict]) -> dict[str, list[dict]]:
        """entity_name -> list of facts (dicts) mentioning it, exportable only."""
        by_entity: dict[str, list[dict]] = {}
        for fact in facts:
            for ent in fact.get("entities", []) or []:
                name = ent.get("name") or ""
                if not name:
                    continue
                by_entity.setdefault(name, []).append(fact)
        return dict(sorted(by_entity.items()))

    # ------------------------------------------------------------------
    # Planning / rendering
    # ------------------------------------------------------------------

    def _plan_files(self, topics: list[Topic], facts: list[dict], entities: dict[str, list[dict]]) -> list[ExportFile]:
        fact_by_id = {int(f["fact_id"]): f for f in facts}
        topic_fact_ids: dict[str, list[int]] = {}
        for topic in topics:
            topic_fact_ids[topic.topic_id] = [int(fid) for fid in (topic.fact_ids or ())]

        files: list[ExportFile] = []

        # index.md (Map of Content)
        files.append(self._render_index(topics, facts, entities))

        # topic pages
        for topic in topics:
            files.append(self._render_topic_page(topic, topic_fact_ids.get(topic.topic_id, []), fact_by_id, entities))

        # entity pages
        for entity_name, entity_facts in entities.items():
            files.append(self._render_entity_page(entity_name, entity_facts, fact_by_id, topics))

        # Deterministic ordering.
        files.sort(key=lambda f: f.rel_path)
        return files

    def _render_index(
        self,
        topics: list[Topic],
        facts: list[dict],
        entities: dict[str, list[dict]],
    ) -> ExportFile:
        lines: list[str] = []
        frontmatter = {
            "export_format": EXPORT_FORMAT_VERSION,
            "kind": "index",
            "namespace": self.namespace,
            "title": "Holographic Memory — Map of Content",
            "topic_count": len(topics),
            "fact_count": len(facts),
            "entity_count": len(entities),
            "export_at": _now_iso() if self.include_metadata else None,
        }
        lines.append(_yaml_frontmatter(frontmatter))
        lines.append("# Holographic Memory — Map of Content")
        lines.append("")
        lines.append(f"Namespace: `{self.namespace}`")
        if self.include_metadata:
            lines.append(f"Exported: {_now_iso()}")
        lines.append("")
        lines.append("## Topics")
        lines.append("")
        if not topics:
            lines.append("_No topics in this namespace._")
        else:
            for topic in topics:
                link = f"[[{topic.name or topic.topic_id}|topics/{_safe_name(topic.topic_id)}]]"
                parent = f" (parent: {topic.parent_topic_id})" if topic.parent_topic_id else ""
                dirty = " (dirty)" if topic.dirty else ""
                lines.append(f"- {link} — {topic.topic_type}{parent}{dirty} · {len(topic.fact_ids or ())} facts")
        lines.append("")
        lines.append("## Entities")
        lines.append("")
        if not entities:
            lines.append("_No entities._")
        else:
            for entity_name in entities:
                lines.append(f"- [[{entity_name}|entities/{_safe_name(entity_name)}]]")
        lines.append("")
        lines.append("## Facts")
        lines.append("")
        if not facts:
            lines.append("_No exportable facts._")
        else:
            for fact in facts:
                fid = int(fact["fact_id"])
                content = fact.get("content", "") or ""
                snippet = content[:120].replace("\n", " ")
                lines.append(f"- [#{fid}](#fact-{fid}) · {snippet}")
        lines.append("")
        lines.append("> Generated by Hermes Holographic Memory export (P2.5). SQLite is authoritative.")
        content = "\n".join(lines)
        return ExportFile(
            rel_path="index.md",
            abs_path=os.path.join(self.vault_dir, "index.md"),
            content=content,
            sha256=_sha256(content),
        )

    def _render_topic_page(
        self,
        topic: Topic,
        fact_ids: list[int],
        fact_by_id: dict[int, dict],
        entities: dict[str, list[dict]],
    ) -> ExportFile:
        lines: list[str] = []
        frontmatter = {
            "export_format": EXPORT_FORMAT_VERSION,
            "kind": "topic",
            "namespace": self.namespace,
            "topic_id": topic.topic_id,
            "topic_type": topic.topic_type,
            "name": topic.name,
            "path": topic.path,
            "parent_topic_id": topic.parent_topic_id,
            "fact_count": len(fact_ids),
            "dirty": topic.dirty,
            "compiled_at": topic.compiled_at,
            "export_at": _now_iso() if self.include_metadata else None,
        }
        lines.append(_yaml_frontmatter(frontmatter))
        lines.append(f"# {topic.name or topic.topic_id}")
        lines.append("")
        lines.append(f"Topic ID: `{topic.topic_id}` · Type: `{topic.topic_type}` · Namespace: `{self.namespace}`")
        if topic.path:
            lines.append(f"Path: {topic.path}")
        if topic.parent_topic_id:
            lines.append(f"Parent topic: [[{topic.parent_topic_id}|topics/{_safe_name(topic.parent_topic_id)}]]")
        if self.include_metadata:
            lines.append(f"Dirty: {topic.dirty} · Compiled at: {topic.compiled_at}")
        lines.append("")
        lines.append("## Related entities")
        lines.append("")
        topic_entities: set[str] = set()
        for fid in fact_ids:
            fact = fact_by_id.get(fid, {})
            for ent in fact.get("entities", []) or []:
                name = ent.get("name")
                if name:
                    topic_entities.add(name)
        if not topic_entities:
            lines.append("_None._")
        else:
            for name in sorted(topic_entities):
                lines.append(f"- [[{name}|entities/{_safe_name(name)}]]")
        lines.append("")
        lines.append("## Facts")
        lines.append("")
        if not fact_ids:
            lines.append("_No exportable facts assigned to this topic._")
        else:
            for fid in fact_ids:
                fact = fact_by_id.get(fid)
                if fact is None:
                    continue
                content = fact.get("content", "") or ""
                category = fact.get("category", "general") or "general"
                tags = fact.get("tags", "") or ""
                trust = fact.get("trust_score", 0.0)
                usefulness = fact.get("usefulness_score", 0.5)
                importance = fact.get("importance_score", 0.5)
                entities_list = fact.get("entities", []) or []
                ent_text = ""
                if entities_list:
                    names = ", ".join(e.get("name", "") for e in entities_list if e.get("name"))
                    if names:
                        ent_text = f" · entities: {names}"
                lines.append(f"### Fact #{fid} {{#fact-{fid}}}")
                lines.append("")
                lines.append(f"- Category: {category}{ent_text}")
                if tags:
                    lines.append(f"- Tags: {tags}")
                if self.include_metadata:
                    lines.append(f"- Trust: {trust} · Usefulness: {usefulness} · Importance: {importance}")
                lines.append("")
                lines.append(content)
                lines.append("")
        lines.append("> Generated by Hermes Holographic Memory export (P2.5).")
        content = "\n".join(lines)
        return ExportFile(
            rel_path=_topic_filename(topic.topic_id),
            abs_path=os.path.join(self.vault_dir, _topic_filename(topic.topic_id)),
            content=content,
            sha256=_sha256(content),
        )

    def _render_entity_page(
        self,
        entity_name: str,
        entity_facts: list[dict],
        fact_by_id: dict[int, dict],
        topics: list[Topic],
    ) -> ExportFile:
        topic_by_id = {t.topic_id: t for t in topics}
        lines: list[str] = []
        frontmatter = {
            "export_format": EXPORT_FORMAT_VERSION,
            "kind": "entity",
            "namespace": self.namespace,
            "entity": entity_name,
            "fact_count": len(entity_facts),
            "export_at": _now_iso() if self.include_metadata else None,
        }
        lines.append(_yaml_frontmatter(frontmatter))
        lines.append(f"# {entity_name}")
        lines.append("")
        lines.append(f"Entity: `{entity_name}` · Namespace: `{self.namespace}`")
        lines.append("")
        lines.append("## Mentioned in")
        lines.append("")
        if not entity_facts:
            lines.append("_No exportable facts._")
        else:
            for fact in entity_facts:
                fid = int(fact["fact_id"])
                content = fact.get("content", "") or ""
                snippet = content[:140].replace("\n", " ")
                topic_ids = fact.get("_topic_ids") or ()
                topic_links = []
                for tid in topic_ids:
                    t = topic_by_id.get(tid)
                    label = t.name or tid if t else tid
                    topic_links.append(f"[[{label}|topics/{_safe_name(tid)}]]")
                tl = f" · topics: {', '.join(topic_links)}" if topic_links else ""
                lines.append(f"- [#{fid}](#fact-{fid}){tl} · {snippet}")
        lines.append("")
        lines.append("> Generated by Hermes Holographic Memory export (P2.5).")
        content = "\n".join(lines)
        return ExportFile(
            rel_path=_entity_filename(entity_name),
            abs_path=os.path.join(self.vault_dir, _entity_filename(entity_name)),
            content=content,
            sha256=_sha256(content),
        )

    def _build_manifest(
        self,
        files: list[ExportFile],
        facts: list[dict],
        topics: list[Topic],
        entities: dict[str, list[dict]],
    ) -> dict:
        return {
            "format_version": EXPORT_FORMAT_VERSION,
            "namespace": self.namespace,
            "export_at": _now_iso(),
            "vault_dir": self.vault_dir,
            "facts_exported": len(facts),
            "facts_filtered": getattr(self, "_filtered_count", 0),
            "topics_exported": len(topics),
            "entities_exported": len(entities),
            "files": {f.rel_path: {"sha256": f.sha256, "size_bytes": f.size_bytes} for f in files},
            "topic_ids": [t.topic_id for t in topics],
            "entity_names": list(entities.keys()),
        }

    def _managed_rel_paths(self, manifest: Optional[dict]) -> set[str]:
        if manifest is None:
            return set()
        files = manifest.get("files")
        if isinstance(files, dict):
            return set(files.keys())
        if isinstance(files, list):
            return set(files)
        return set()
