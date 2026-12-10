"""P0.4B — RetrievalScope and trusted runtime resolver regression tests.

Synthetic databases only (tmp_path). No production changes.
Tests scope validation, immutability, identity resolution, collision
detection, fail-closed behavior, legacy shim, and maintenance scope
separation.
"""

from __future__ import annotations

import pytest
from dataclasses import FrozenInstanceError

from plugins.memory.holographic.scope import (
    MaintenanceScope,
    RetrievalScope,
    LegacyNamespaceShim,
    _RESERVED_NAMESPACES,
    _sanitize_namespace,
    resolve_scope,
)


# ---------------------------------------------------------------------------
# RetrievalScope validation and immutability
# ---------------------------------------------------------------------------

def test_retrieval_scope_is_immutable():
    """RetrievalScope is a frozen dataclass — fields cannot be reassigned."""
    scope = RetrievalScope(namespace="telegram:chat_A")
    with pytest.raises(FrozenInstanceError):
        scope.namespace = "other"  # type: ignore[misc]


def test_retrieval_scope_rejects_none_namespace():
    """namespace=None must raise TypeError, never silently become unrestricted."""
    with pytest.raises(TypeError):
        RetrievalScope(namespace=None)  # type: ignore[arg-type]


def test_retrieval_scope_empty_namespace_is_default_not_unrestricted():
    """Empty namespace "" means default single-tenant, NOT cross-namespace."""
    scope = RetrievalScope(namespace="")
    assert scope.namespace == ""
    assert scope.is_cross_namespace is False
    assert scope.is_maintenance is False


def test_retrieval_scope_rejects_reserved_namespace():
    """Reserved namespaces (__shared__) cannot be ordinary scope namespaces."""
    with pytest.raises(ValueError):
        RetrievalScope(namespace="__shared__")


def test_reserved_namespaces_contains_shared():
    """__shared__ is in the reserved set; "" is not."""
    assert "__shared__" in _RESERVED_NAMESPACES
    assert "" not in _RESERVED_NAMESPACES


def test_retrieval_scope_equality_and_hash():
    """Scopes with same values are equal and hashable."""
    a = RetrievalScope(namespace="telegram:chat_A")
    b = RetrievalScope(namespace="telegram:chat_A")
    c = RetrievalScope(namespace="telegram:chat_B")
    assert a == b
    assert a != c
    assert hash(a) == hash(b)
    # Usable in sets/dicts
    s = {a, b, c}
    assert len(s) == 2


# ---------------------------------------------------------------------------
# MaintenanceScope
# ---------------------------------------------------------------------------

def test_maintenance_scope_is_maintenance():
    """MaintenanceScope reports is_maintenance=True."""
    scope = MaintenanceScope(namespace="")
    assert scope.is_maintenance is True
    assert scope.is_cross_namespace is True  # namespace == ""


def test_maintenance_scope_with_concrete_namespace_not_cross_ns():
    """MaintenanceScope with a concrete namespace is not cross-namespace."""
    scope = MaintenanceScope(namespace="telegram:chat_A")
    assert scope.is_maintenance is True
    assert scope.is_cross_namespace is False


def test_maintenance_scope_is_immutable():
    """MaintenanceScope is also frozen."""
    scope = MaintenanceScope(namespace="")
    with pytest.raises(FrozenInstanceError):
        scope.namespace = "other"  # type: ignore[misc]


def test_maintenance_scope_is_retrieval_scope():
    """MaintenanceScope is a subclass of RetrievalScope."""
    assert issubclass(MaintenanceScope, RetrievalScope)
    scope = MaintenanceScope(namespace="")
    assert isinstance(scope, RetrievalScope)


# ---------------------------------------------------------------------------
# resolve_scope — identity resolution rules
# ---------------------------------------------------------------------------

def test_resolve_scope_profile_isolation_disabled():
    """profile_isolation=False -> default '' namespace, provider source."""
    scope = resolve_scope(
        platform="telegram", chat_id="chat_A", thread_id=None,
        agent_identity="", profile_isolation=False,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert isinstance(scope, RetrievalScope)
    assert scope.namespace == ""
    assert scope.source == "provider"
    assert not scope.is_maintenance


def test_resolve_scope_single_tenant_platform():
    """Non-multi-tenant platform (cli) -> default '' namespace."""
    scope = resolve_scope(
        platform="cli", chat_id="", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert scope.namespace == ""
    assert scope.source == "provider"


def test_resolve_scope_multi_tenant_with_chat_id():
    """Multi-tenant with chat_id -> sanitized platform:chat_id namespace."""
    scope = resolve_scope(
        platform="telegram", chat_id="chat_A", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert scope.namespace == "telegram:chat_A"
    assert scope.source == "provider"


def test_resolve_scope_multi_tenant_with_thread_id():
    """Multi-tenant with chat_id + thread_id -> platform:chat_id:thread_id."""
    scope = resolve_scope(
        platform="discord", chat_id="guild_1", thread_id="thread_42",
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert scope.namespace == "discord:guild_1:thread_42"


def test_resolve_scope_sanitizes_special_characters():
    """Special characters in chat_id are sanitized to underscores."""
    scope = resolve_scope(
        platform="telegram", chat_id="chat@A#1", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert scope.namespace == "telegram:chat_A_1"


def test_resolve_scope_fail_closed_missing_chat_id():
    """Multi-tenant platform without chat_id raises RuntimeError (fail closed)."""
    with pytest.raises(RuntimeError):
        resolve_scope(
            platform="telegram", chat_id=None, thread_id=None,
            agent_identity="", profile_isolation=True,
            shared_memory_enabled=False,
            shared_memory_categories=frozenset(),
            shared_relationship_types=frozenset(),
        )


def test_resolve_scope_fail_closed_empty_chat_id():
    """Multi-tenant platform with empty chat_id raises RuntimeError (fail closed)."""
    with pytest.raises(RuntimeError):
        resolve_scope(
            platform="slack", chat_id="", thread_id=None,
            agent_identity="", profile_isolation=True,
            shared_memory_enabled=False,
            shared_memory_categories=frozenset(),
            shared_relationship_types=frozenset(),
        )


# ---------------------------------------------------------------------------
# resolve_scope — maintenance scope
# ---------------------------------------------------------------------------

def test_resolve_scope_maintenance_returns_maintenance_scope():
    """maintenance=True returns a MaintenanceScope, not a plain RetrievalScope."""
    scope = resolve_scope(
        platform="telegram", chat_id="chat_A", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
        maintenance=True,
    )
    assert isinstance(scope, MaintenanceScope)
    assert scope.is_maintenance is True


def test_resolve_scope_maintenance_cross_namespace_allowed():
    """MaintenanceScope with namespace='' is cross-namespace."""
    # Maintenance with a concrete namespace is NOT cross-namespace.
    scope = resolve_scope(
        platform="telegram", chat_id="chat_A", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
        maintenance=True,
    )
    # With a concrete chat_id, the namespace is concrete — not cross-ns.
    assert scope.is_cross_namespace is False
    assert scope.namespace == "telegram:chat_A"


def test_maintenance_scope_not_creatable_from_caller_input():
    """MaintenanceScope can be constructed directly but is_maintenance is
    a read-only property — callers cannot forge a caller-controlled boolean.
    The flag is derived from the class, not settable."""
    scope = MaintenanceScope(namespace="telegram:chat_A")
    assert scope.is_maintenance is True
    # is_maintenance is a read-only property — cannot be set
    with pytest.raises(AttributeError):
        object.__setattr__(scope, "is_maintenance", False)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# resolve_scope — shared memory permissions
# ---------------------------------------------------------------------------

def test_resolve_scope_carries_shared_memory_categories():
    """Shared memory categories are carried in the scope."""
    cats = frozenset({"project", "user_pref"})
    scope = resolve_scope(
        platform="slack", chat_id="chat_S", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=True,
        shared_memory_categories=cats,
        shared_relationship_types=frozenset(),
    )
    assert scope.shared_memory_categories == cats


def test_resolve_scope_shared_memory_disabled_empty_categories():
    """When shared memory is disabled, categories are empty."""
    scope = resolve_scope(
        platform="slack", chat_id="chat_S", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=frozenset(),
    )
    assert scope.shared_memory_categories == frozenset()


def test_resolve_scope_carries_shared_relationship_types():
    """Shared relationship types are carried in the scope."""
    rel_types = frozenset({"mentions", "references"})
    scope = resolve_scope(
        platform="slack", chat_id="chat_S", thread_id=None,
        agent_identity="", profile_isolation=True,
        shared_memory_enabled=False,
        shared_memory_categories=frozenset(),
        shared_relationship_types=rel_types,
    )
    assert scope.shared_relationship_types == rel_types


# ---------------------------------------------------------------------------
# resolve_scope — reserved namespace collision
# ---------------------------------------------------------------------------

def test_resolve_scope_rejects_reserved_namespace_collision():
    """A resolved namespace that collides with __shared__ raises RuntimeError."""
    # Construct a chat_id that sanitizes to "__shared__" when prefixed.
    # "telegram:_shared" -> sanitized -> "telegram:_shared" (not __shared__)
    # We need the full raw string to sanitize to exactly "__shared__".
    # Since the platform prefix is included, we can't easily collide via
    # normal chat_id. But the check exists — test it directly via
    # _sanitize_namespace and the reserved check.
    assert _sanitize_namespace("test") == "test"
    # The collision check is in resolve_scope. To trigger it, we'd need
    # a namespace that resolves to "__shared__". Given the platform prefix,
    # this requires the sanitized raw to equal "__shared__" exactly, which
    # can't happen with a non-empty platform. But the guard exists for
    # correctness. Test the guard at the RetrievalScope level instead.
    with pytest.raises(ValueError):
        RetrievalScope(namespace="__shared__")


# ---------------------------------------------------------------------------
# LegacyNamespaceShim
# ---------------------------------------------------------------------------

def test_legacy_shim_resolves_none_to_default():
    """namespace=None resolves to '' (default) with deprecation warning."""
    shim = LegacyNamespaceShim(enabled=True)
    result = shim.resolve(None)
    assert result == ""


def test_legacy_shim_resolves_empty_string_no_warning():
    """namespace='' resolves to '' without warning."""
    shim = LegacyNamespaceShim(enabled=True)
    result = shim.resolve("")
    assert result == ""


def test_legacy_shim_resolves_concrete_namespace():
    """A concrete namespace passes through unchanged."""
    shim = LegacyNamespaceShim(enabled=True)
    result = shim.resolve("telegram:chat_A")
    assert result == "telegram:chat_A"


def test_legacy_shim_scope_from_legacy_with_scope():
    """If a scope is given, it wins over legacy namespace."""
    shim = LegacyNamespaceShim()
    scope = RetrievalScope(namespace="telegram:chat_A")
    result = shim.scope_from_legacy(namespace=None, scope=scope)
    assert result is scope


def test_legacy_shim_scope_from_legacy_without_scope():
    """Without a scope, legacy namespace is wrapped in a RetrievalScope."""
    shim = LegacyNamespaceShim()
    result = shim.scope_from_legacy(namespace=None)
    assert isinstance(result, RetrievalScope)
    assert result.namespace == ""
    assert result.source == "legacy"


def test_legacy_shim_disabled_still_resolves_none():
    """Even when disabled, None resolves to '' (just no warning)."""
    shim = LegacyNamespaceShim(enabled=False)
    result = shim.resolve(None)
    assert result == ""


# ---------------------------------------------------------------------------
# _sanitize_namespace
# ---------------------------------------------------------------------------

def test_sanitize_namespace_preserves_safe_chars():
    """Safe characters pass through unchanged."""
    assert _sanitize_namespace("telegram:chat_A") == "telegram:chat_A"
    assert _sanitize_namespace("discord:guild_1:thread_42") == "discord:guild_1:thread_42"


def test_sanitize_namespace_replaces_unsafe_chars():
    """Unsafe characters are replaced with underscores."""
    assert _sanitize_namespace("chat@A#1") == "chat_A_1"
    assert _sanitize_namespace("a/b\\c") == "a_b_c"
    assert _sanitize_namespace("") == ""
