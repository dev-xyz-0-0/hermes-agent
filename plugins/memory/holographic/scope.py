"""Trusted retrieval scope resolution for holographic memory.

Provides an immutable, validated :class:`RetrievalScope` for ordinary runtime
retrieval and a privileged :class:`MaintenanceScope` subclass for
maintenance/backup/restore operations. Scopes are resolved exclusively by
:func:`resolve_scope` from trusted runtime identity and configuration — never
from caller input.

This is P0.4B implementation. It introduces the scope type and resolver but
does NOT refactor store/retriever methods (reserved for P0.4C.1/C.2). The
provider wires the resolved scope into its existing ``self._namespace`` field
so all current call sites continue to work unchanged.

Constraints:
- Python stdlib only (dataclasses, re, logging). No sqlite3 needed here.
- No schema migrations, no namespace rekeying, no new dependencies.
- ``namespace=None`` is never interpreted as unrestricted access.
- Empty namespace ``""`` means the default single-tenant namespace.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Same sanitization regex as plugins/memory/holographic/__init__.py — kept
# in sync intentionally so scope resolution and provider resolution agree.
_NAMESPACE_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_.:-]")

# Platforms where one gateway process serves multiple independent chats and
# therefore MUST have a resolvable chat identity (fail closed otherwise).
_MULTI_TENANT_PLATFORMS: frozenset[str] = frozenset({
    "telegram", "discord", "slack", "whatsapp", "homeassistant", "signal",
})

# The shared-memory namespace. Reserved — never assignable to an ordinary chat.
_DEFAULT_SHARED_NAMESPACE: str = "__shared__"

# Namespaces reserved for system use. Ordinary chat namespaces can never
# collide with these. Note: "" (empty/default) is NOT reserved — it is the
# valid single-tenant namespace.
_RESERVED_NAMESPACES: frozenset[str] = frozenset({_DEFAULT_SHARED_NAMESPACE})


@dataclass(frozen=True)
class RetrievalScope:
    """Immutable, validated retrieval scope for ordinary runtime access.

    Never constructed from caller input. Resolved exclusively by
    :func:`resolve_scope` from trusted session identity and configuration.

    Attributes:
        namespace: Active namespace filter. ``""`` means the default
            (single-tenant) namespace — never unrestricted/cross-namespace
            access.
        shared_memory_categories: Categories allowed for shared-memory reads.
            Empty when shared memory is disabled.
        shared_relationship_types: Relationship types allowed for shared-memory
            reads. Empty when shared relationships are disabled.
        source: Trusted origin of the scope — always ``"provider"`` for
            ordinary runtime scopes.
    """

    namespace: str
    shared_memory_categories: frozenset[str] = frozenset()
    shared_relationship_types: frozenset[str] = frozenset()
    source: str = "provider"

    def __post_init__(self) -> None:
        if self.namespace is None:
            raise TypeError("RetrievalScope.namespace must be a str, not None")
        # Normalize None -> "" but never allow None to persist.
        object.__setattr__(self, "namespace", self.namespace or "")
        # Guard against reserved-namespace collisions for ordinary scopes.
        if self.namespace in _RESERVED_NAMESPACES:
            raise ValueError(
                f"Reserved namespace {self.namespace!r} cannot be used as an "
                f"ordinary RetrievalScope namespace"
            )

    @property
    def is_cross_namespace(self) -> bool:
        """Always False — ordinary scopes can never be cross-namespace."""
        return False

    @property
    def is_maintenance(self) -> bool:
        """Always False — ordinary scopes are never privileged."""
        return False

    def with_shared_memory(
        self, categories: frozenset[str], relationship_types: frozenset[str] | None = None,
    ) -> "RetrievalScope":
        """Return a copy with shared-memory permissions enabled.

        Intended for maintenance/internal use. Ordinary runtime scopes keep
        their existing shared-memory configuration from resolution time.
        """
        if relationship_types is None:
            relationship_types = self.shared_relationship_types
        return RetrievalScope(
            namespace=self.namespace,
            shared_memory_categories=categories,
            shared_relationship_types=relationship_types,
            source=self.source,
        )


@dataclass(frozen=True)
class MaintenanceScope(RetrievalScope):
    """Privileged retrieval scope for maintenance/backup/restore operations.

    May opt into cross-namespace access (``namespace == ""``) explicitly.
    Created only by internal trusted code via :func:`resolve_scope` with
    ``maintenance=True`` — never from caller input and never with a
    caller-controlled ``is_maintenance`` boolean.
    """

    source: str = "maintenance"

    @property
    def is_cross_namespace(self) -> bool:
        """True when namespace is empty — explicit cross-namespace maintenance."""
        return self.namespace == ""

    @property
    def is_maintenance(self) -> bool:
        return True


def _sanitize_namespace(raw: str) -> str:
    """Sanitize a raw namespace string, preserving the existing format."""
    return _NAMESPACE_SANITIZE_RE.sub("_", raw)


def resolve_scope(
    *,
    platform: str,
    chat_id: str | None,
    thread_id: str | None,
    agent_identity: str,
    profile_isolation: bool,
    shared_memory_enabled: bool,
    shared_memory_categories: frozenset[str],
    shared_relationship_types: frozenset[str],
    maintenance: bool = False,
) -> RetrievalScope | MaintenanceScope:
    """Resolve the trusted RetrievalScope for this session.

    Resolution is derived exclusively from trusted runtime identity and
    configuration — never from caller input.

    Rules (in order):
    1. ``profile_isolation`` disabled -> default ``""`` namespace (legacy shared
       behavior, explicit opt-out).
    2. Platform not multi-tenant -> default ``""`` namespace (single-tenant per
       process, unchanged from pre-PR-3 behavior).
    3. Multi-tenant platform without ``chat_id`` -> fail closed
       (:exc:`RuntimeError`). Never fall back to a global/shared bucket.
    4. Multi-tenant platform with ``chat_id`` -> sanitized
       ``platform:chat_id[:thread_id]``.
    5. ``maintenance=True`` -> :class:`MaintenanceScope`, may be cross-namespace
       when ``namespace == ""``.
    6. Otherwise -> ordinary :class:`RetrievalScope` with concrete namespace.

    Reserved-namespace collisions (e.g. a resolved chat namespace equal to
    ``__shared__``) raise :exc:`RuntimeError`.

    Raises:
        RuntimeError: If required runtime identity is missing for a
            multi-tenant platform, or if the resolved namespace collides with
            a reserved namespace.
    """
    if not profile_isolation:
        return RetrievalScope(
            namespace="",
            shared_memory_categories=shared_memory_categories,
            shared_relationship_types=shared_relationship_types,
            source="provider",
        )

    if platform not in _MULTI_TENANT_PLATFORMS:
        return RetrievalScope(
            namespace="",
            shared_memory_categories=shared_memory_categories,
            shared_relationship_types=shared_relationship_types,
            source="provider",
        )

    if not chat_id:
        # Fail closed — never fall back to a global/shared bucket.
        raise RuntimeError(
            "holographic: platform=%r has no resolvable chat identity — "
            "failing closed rather than risk mixing one chat's memory "
            "with another's." % (platform,)
        )

    raw = f"{platform}:{chat_id}" + (f":{thread_id}" if thread_id else "")
    namespace = _sanitize_namespace(raw)

    # Guard against reserved namespace collisions.
    if namespace in _RESERVED_NAMESPACES:
        raise RuntimeError(
            "holographic: resolved namespace %r collides with a reserved "
            "namespace — refusing to initialize." % (namespace,)
        )

    base_kwargs = dict(
        namespace=namespace,
        shared_memory_categories=shared_memory_categories,
        shared_relationship_types=shared_relationship_types,
    )

    if maintenance:
        return MaintenanceScope(source="maintenance", **base_kwargs)  # type: ignore[arg-type]

    return RetrievalScope(source="provider", **base_kwargs)


class LegacyNamespaceShim:
    """Temporary backward-compatibility shim for the namespace=None transition.

    During the transition window, old code that passes ``namespace=None`` or
    ``namespace=""`` to store/retriever methods is still accepted but emits a
    deprecation warning for ``None``. After the removal checkpoint,
    ``namespace=None`` is rejected outright.

    REMOVAL CHECKPOINT: Remove this shim and the ``namespace=None`` default
    from all store/retriever methods after all internal callers pass a
    :class:`RetrievalScope` instead (scheduled for P0.4C.1/C.2).
    """

    def __init__(self, *, enabled: bool = True, removal_version: str = "P0.4C"):
        self.enabled = enabled
        self.removal_version = removal_version

    def resolve(self, namespace: str | None = None) -> str:
        """Resolve a legacy namespace argument to a concrete namespace string.

        - ``None`` -> ``""`` (default namespace), with deprecation warning
        - ``""`` -> ``""`` (default namespace, no warning — already concrete)
        - Any other string -> returned as-is
        """
        if namespace is None:
            if self.enabled:
                logger.warning(
                    "DEPRECATED: namespace=None is deprecated and will be "
                    "rejected in %s. Use a RetrievalScope or pass an explicit "
                    "namespace string instead.",
                    self.removal_version,
                )
            return ""
        return namespace

    def scope_from_legacy(
        self, namespace: str | None = None, scope: RetrievalScope | None = None,
    ) -> RetrievalScope:
        """Return a :class:`RetrievalScope` from a legacy namespace argument.

        If ``scope`` is given, it wins. Otherwise, ``namespace`` (possibly
        None) is resolved through the shim and wrapped in a scope with
        ``source="legacy"``. This is a transitional path only.
        """
        if scope is not None:
            return scope
        ns = self.resolve(namespace)
        return RetrievalScope(namespace=ns, source="legacy")


__all__ = [
    "RetrievalScope",
    "MaintenanceScope",
    "resolve_scope",
    "LegacyNamespaceShim",
    "_sanitize_namespace",
    "_DEFAULT_SHARED_NAMESPACE",
    "_RESERVED_NAMESPACES",
    "_MULTI_TENANT_PLATFORMS",
]
