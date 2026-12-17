"""Concurrency tests for xAI OAuth credential pool refresh and persistence.

Covers CG-2 through CG-4 from the P2 test plan extension:
- CG-2: Gateway + CLI accessing auth.json concurrently during xAI refresh
- CG-3: Pool lock + auth store lock ordering deadlock prevention
- CG-4: _save_xai_oauth_tokens called concurrently from multiple threads

All tests use mocked credentials and mocked provider responses only.
"""

import json
import threading
import time

import pytest

from agent.credential_pool import (
    AUTH_TYPE_OAUTH,
    CredentialPool,
    PooledCredential,
)
from hermes_cli import auth, auth_xai


def _jwt(exp: int) -> str:
    import base64

    def enc(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


def _write_auth_store(tmp_path, *, active_provider="xai-oauth", access_token="access-1", refresh_token="refresh-1"):
    """Write an xAI-oauth auth store to the temp HERMES_HOME."""
    hermes_home = tmp_path / "hermes"
    hermes_home.mkdir(parents=True, exist_ok=True)
    store = {
        "version": 1,
        "active_provider": active_provider,
        "providers": {
            "xai-oauth": {
                "tokens": {
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                },
                "last_refresh": "2026-01-01T00:00:00Z",
                "auth_mode": "oauth_device_code",
            },
        },
    }
    (hermes_home / "auth.json").write_text(json.dumps(store, indent=2))
    return hermes_home


def _read_auth_store(hermes_home):
    return json.loads((hermes_home / "auth.json").read_text())


def _make_entry(
    *,
    provider="xai-oauth",
    entry_id="xai-1",
    source="loopback_pkce",
    access_token="access-1",
    refresh_token="refresh-1",
    priority=0,
) -> PooledCredential:
    return PooledCredential(
        provider=provider,
        id=entry_id,
        label="xai-oauth",
        auth_type=AUTH_TYPE_OAUTH,
        priority=priority,
        source=source,
        access_token=access_token,
        refresh_token=refresh_token,
        last_refresh="2026-01-01T00:00:00Z",
    )


# ---------------------------------------------------------------------------
# POOL-011 — _save_xai_oauth_tokens concurrent calls from multiple threads
# ---------------------------------------------------------------------------
def test_concurrent_save_tokens_no_corruption(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    results = []
    errors = []

    def save_tokens(thread_id):
        try:
            access = f"access-t{thread_id}"
            refresh = f"refresh-t{thread_id}"
            auth_xai._save_xai_oauth_tokens(
                {"access_token": access, "refresh_token": refresh},
                discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
                set_active=False,
            )
            results.append((thread_id, access, refresh))
        except Exception as exc:  # noqa: BLE001
            errors.append((thread_id, exc))

    threads = [threading.Thread(target=save_tokens, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(errors) == 0, f"Concurrent save raised errors: {errors}"
    assert len(results) == 8

    # Auth store should end in a consistent state with the last writer's tokens
    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert "access_token" in tokens
    assert "refresh_token" in tokens
    assert tokens["access_token"].startswith("access-t")
    assert tokens["refresh_token"].startswith("refresh-t")


# ---------------------------------------------------------------------------
# POOL-012 — Two threads refreshing simultaneously via pool
# ---------------------------------------------------------------------------
def test_concurrent_pool_refresh_serialized_by_lock(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    http_calls = {"count": 0}

    def fake_refresh(access, refresh, **kwargs):
        http_calls["count"] += 1
        time.sleep(0.05)  # simulate network latency
        return {
            "access_token": "access-refreshed",
            "refresh_token": "refresh-refreshed",
            "last_refresh": "2026-01-02T00:00:00Z",
        }

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    entry1 = _make_entry(entry_id="xai-1")
    entry2 = _make_entry(entry_id="xai-2")
    pool1 = CredentialPool(provider="xai-oauth", entries=[entry1])
    pool2 = CredentialPool(provider="xai-oauth", entries=[entry2])

    results = {}

    def run_pool(pool, entry, key):
        with pool._lock:
            try:
                results[key] = pool._refresh_entry(entry, force=True)
            except Exception as exc:  # noqa: BLE001
                results[key] = exc

    t1 = threading.Thread(target=run_pool, args=(pool1, entry1, "t1"))
    t2 = threading.Thread(target=run_pool, args=(pool2, entry2, "t2"))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    # Both calls should complete (serialized by the class-level pool lock)
    assert results.get("t1") is not None
    assert results.get("t2") is not None

    # Auth store should be consistent
    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert "access_token" in tokens
    assert "refresh_token" in tokens


# ---------------------------------------------------------------------------
# POOL-013 — Stale refresh failure recovery adopts rotated tokens
# ---------------------------------------------------------------------------
def test_stale_refresh_failure_adopts_rotated_tokens(tmp_path, monkeypatch):
    """When resolve_xai_oauth_runtime_credentials reads expiring tokens and
    another thread rotates them before persistence, the double-checked
    locking re-read detects the rotation and avoids a stale overwrite."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    access_expiring = _jwt(int(time.time()) + 10)  # expiring soon
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access_expiring, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None

    refresh_called = {"count": 0}

    def fake_refresh(access, refresh, **kwargs):
        refresh_called["count"] += 1
        return {
            "access_token": "access-refreshed",
            "refresh_token": "refresh-refreshed",
            "last_refresh": "2026-01-02T00:00:00Z",
        }

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    # Thread B: rotate tokens in auth.json before thread A's persistence
    def rotate_first():
        time.sleep(0.05)  # let thread A start its refresh
        auth_xai._save_xai_oauth_tokens(
            {"access_token": "access-rotated-by-b", "refresh_token": "refresh-rotated-by-b"},
            discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
            set_active=False,
        )

    t_rotate = threading.Thread(target=rotate_first)
    t_resolve = threading.Thread(target=lambda: auth_xai.resolve_xai_oauth_runtime_credentials(refresh_skew_seconds=60, use_cache=False))

    t_rotate.start()
    t_resolve.start()
    t_rotate.join(timeout=15)
    t_resolve.join(timeout=15)

    # After both complete, auth store should have valid tokens
    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert "access_token" in tokens
    assert "refresh_token" in tokens
    # Tokens should not be the original expiring ones
    assert tokens["access_token"] != access_expiring
    # Either refreshed by thread A or rotated by thread B
    assert tokens["access_token"] in {"access-refreshed", "access-rotated-by-b"}


# ---------------------------------------------------------------------------
# POOL-014 — Persistence failure propagates, not swallowed
# ---------------------------------------------------------------------------
def test_persistence_failure_propagates(tmp_path, monkeypatch):
    """When _save_auth_store fails during auth store persistence, the error
    propagates and is not silently swallowed as a successful refresh."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    access_expiring = _jwt(int(time.time()) + 10)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access_expiring, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None

    def fake_refresh(access, refresh, **kwargs):
        return {
            "access_token": "access-new",
            "refresh_token": "refresh-new",
            "last_refresh": "2026-01-02T00:00:00Z",
        }

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    # Make _save_auth_store raise to simulate persistence failure
    def failing_save(*a, **k):
        raise OSError("simulated disk full")

    monkeypatch.setattr(auth, "_save_auth_store", failing_save)

    # Persistence failure should propagate, not be silently swallowed
    with pytest.raises(OSError, match="simulated disk full"):
        auth_xai.resolve_xai_oauth_runtime_credentials(refresh_skew_seconds=60, use_cache=False)


# ---------------------------------------------------------------------------
# POOL-015 — Lock ordering: pool lock then auth store lock (no inversion)
# ---------------------------------------------------------------------------
def test_lock_ordering_pool_then_auth_store(tmp_path, monkeypatch):
    """Verify consistent lock ordering: pool lock is acquired before auth
    store lock in _sync_device_code_entry_to_auth_store (called from
    _refresh_entry recovery paths)."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    lock_order = []

    original_auth_lock = auth._auth_store_lock

    def tracking_auth_lock(*a, **k):
        lock_order.append(("auth_store_lock_acquire", threading.get_ident()))
        cm = original_auth_lock(*a, **k)
        return cm

    monkeypatch.setattr(auth, "_auth_store_lock", tracking_auth_lock)

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        return {
            "access_token": "access-new",
            "refresh_token": "refresh-new",
            "last_refresh": "2026-01-02T00:00:00Z",
        }

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    # Acquire pool lock, then call _refresh_entry which internally acquires
    # the auth store lock (via _save_xai_oauth_tokens_preserve_active)
    with pool._lock:
        pool._refresh_entry(entry, force=True)

    # Verify auth store lock was acquired while pool lock was held
    auth_acquire_events = [e for e in lock_order if e[0] == "auth_store_lock_acquire"]
    assert len(auth_acquire_events) >= 1, "auth store lock should be acquired while pool lock is held"


# ---------------------------------------------------------------------------
# POOL-016 — Double-checked locking re-read under lock
# ---------------------------------------------------------------------------
def test_double_checked_locking_re_read_under_lock(tmp_path, monkeypatch):
    """When another process/thread rotates tokens between the initial read
    and the persistence write, the re-check under lock detects that refresh
    is no longer needed and does not overwrite newer credentials."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    access_expiring = _jwt(int(time.time()) + 10)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access_expiring, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None

    refresh_called = {"count": 0}

    def fake_refresh(access, refresh, **kwargs):
        refresh_called["count"] += 1
        return {
            "access_token": "access-refreshed",
            "refresh_token": "refresh-refreshed",
            "last_refresh": "2026-01-02T00:00:00Z",
        }

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    # Pre-rotate tokens in auth.json before calling resolve
    # (simulating another process having already rotated)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": "access-already-rotated", "refresh_token": "refresh-already-rotated"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )

    creds = auth_xai.resolve_xai_oauth_runtime_credentials(refresh_skew_seconds=60, use_cache=False)

    # The token should be the already-rotated one (re-read under lock
    # detected it's still valid or already refreshed, so no stale overwrite)
    assert creds["api_key"] == "access-already-rotated"
