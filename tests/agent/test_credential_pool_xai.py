"""Pool-level tests for xAI OAuth credential refresh and invalidation.

Covers POOL-001 through POOL-010 from test-plan.md.

All tests use mocked credentials and mocked provider responses only — no live
network, no live credentials, no live refresh requests.
"""

import json
import threading

from agent.credential_pool import (
    AUTH_TYPE_OAUTH,
    CredentialPool,
    PooledCredential,
)
from hermes_cli import auth
from hermes_cli.auth import AuthError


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


# ---------------------------------------------------------------------------
# POOL-001 — _refresh_entry terminal failure sets last_auth_error.reason
# ---------------------------------------------------------------------------
def test_refresh_entry_terminal_sets_last_auth_error_reason(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        result = pool._refresh_entry(entry, force=True)

    assert result is None
    store = _read_auth_store(hermes_home)
    xai_state = store["providers"]["xai-oauth"]
    assert "last_auth_error" in xai_state
    assert xai_state["last_auth_error"]["reason"] == "credential_pool_refresh_failure"


# ---------------------------------------------------------------------------
# POOL-002 — _refresh_entry terminal failure pops tokens from auth store
# ---------------------------------------------------------------------------
def test_refresh_entry_terminal_pops_tokens(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        pool._refresh_entry(entry, force=True)

    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert "access_token" not in tokens
    assert "refresh_token" not in tokens


# ---------------------------------------------------------------------------
# POOL-003 — _refresh_entry terminal failure removes loopback_pkce entries
# ---------------------------------------------------------------------------
def test_refresh_entry_terminal_removes_loopback_entries(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    loopback = _make_entry(entry_id="xai-1", source="loopback_pkce")
    manual = _make_entry(entry_id="xai-2", source="manual:xai_pkce")
    pool = CredentialPool(provider="xai-oauth", entries=[loopback, manual])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        pool._refresh_entry(loopback, force=True)

    sources = [e.source for e in pool._entries]
    assert "loopback_pkce" not in sources
    assert "manual:xai_pkce" in sources


# ---------------------------------------------------------------------------
# POOL-004 — _refresh_entry recovery path adopts rotated tokens from auth store
# ---------------------------------------------------------------------------
def test_refresh_entry_recovery_adopts_rotated_tokens(tmp_path, monkeypatch):
    """Simulate the concurrent-rotation race: entry matches auth.json initially,
    refresh fails, then _sync_xai_oauth_entry_from_auth_store (called from the
    except block) sees rotated tokens from another process."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    # Entry matches auth.json initially (refresh-1)
    entry = _make_entry(access_token="access-1", refresh_token="refresh-1")
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    # Mock _sync_xai_oauth_entry_from_auth_store: first call returns entry as-is
    # (no rotation yet), second call (from except block) returns rotated tokens.
    call_count = [0]

    def mock_sync(entry_param):
        call_count[0] += 1
        if call_count[0] == 2:
            # Second call: another process rotated tokens in auth.json
            return _make_entry(
                access_token="access-rotated",
                refresh_token="refresh-rotated",
            )
        return entry_param

    monkeypatch.setattr(pool, "_sync_xai_oauth_entry_from_auth_store", mock_sync)

    with pool._lock:
        result = pool._refresh_entry(entry, force=True)

    # Recovery path: adopted rotated tokens, entry still valid
    assert result is not None
    assert result.refresh_token == "refresh-rotated"
    assert result.access_token == "access-rotated"
    assert call_count[0] == 2


# ---------------------------------------------------------------------------
# POOL-005 — _refresh_entry non-terminal error does NOT clear tokens
# ---------------------------------------------------------------------------
def test_refresh_entry_non_terminal_does_not_clear_tokens(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "transient refresh failure",
            provider="xai-oauth",
            code="xai_refresh_transient",
            relogin_required=False,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        pool._refresh_entry(entry, force=True)

    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert tokens.get("access_token") == "access-1"
    assert tokens.get("refresh_token") == "refresh-1"


# ---------------------------------------------------------------------------
# POOL-006 — Concurrent refresh: both fail terminally, tokens end up cleared
# ---------------------------------------------------------------------------
def test_concurrent_refresh_both_fail_tokens_cleared(tmp_path, monkeypatch):
    """Two threads share the same auth store; both refreshes fail terminally.
    One thread clears tokens, the other sees them already cleared or matching
    and does not double-clear. Auth store ends in a consistent state."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    barrier = threading.Barrier(2, timeout=5)

    def fake_refresh(access, refresh, **kwargs):
        barrier.wait()  # ensure both threads read the same initial state
        raise AuthError(
            "refresh_token_reused",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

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
    t1.join(timeout=10)
    t2.join(timeout=10)

    # At least one thread should have returned None (terminal clear)
    assert results.get("t1") is None or results.get("t2") is None

    # Auth store should end in a consistent state: tokens cleared
    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert "access_token" not in tokens
    assert "refresh_token" not in tokens


# ---------------------------------------------------------------------------
# POOL-007 — _sync_xai_oauth_entry_from_auth_store adopts fresher tokens
# ---------------------------------------------------------------------------
def test_sync_xai_entry_adopts_fresher_tokens(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(
        tmp_path,
        access_token="access-newer",
        refresh_token="refresh-newer",
    )
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry(access_token="access-older", refresh_token="refresh-older")
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    with pool._lock:
        synced = pool._sync_xai_oauth_entry_from_auth_store(entry)

    assert synced is not entry
    assert synced.access_token == "access-newer"
    assert synced.refresh_token == "refresh-newer"


# ---------------------------------------------------------------------------
# POOL-008 — _sync_xai_oauth_entry_from_auth_store skips manual entries
# ---------------------------------------------------------------------------
def test_sync_xai_entry_skips_manual_entries(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(
        tmp_path,
        access_token="access-newer",
        refresh_token="refresh-newer",
    )
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry(source="manual:xai_pkce")
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    with pool._lock:
        synced = pool._sync_xai_oauth_entry_from_auth_store(entry)

    assert synced is entry
    assert entry.access_token == "access-1"  # unchanged


# ---------------------------------------------------------------------------
# POOL-009 — last_auth_error contains relogin_required: True after terminal failure
# ---------------------------------------------------------------------------
def test_refresh_entry_terminal_sets_relogin_required(tmp_path, monkeypatch):
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        pool._refresh_entry(entry, force=True)

    store = _read_auth_store(hermes_home)
    xai_state = store["providers"]["xai-oauth"]
    assert xai_state["last_auth_error"]["relogin_required"] is True
    assert xai_state["last_auth_error"]["provider"] == "xai-oauth"
    assert "at" in xai_state["last_auth_error"]


# ---------------------------------------------------------------------------
# POOL-010 — Non-terminal error skips terminal-clear block entirely
# ---------------------------------------------------------------------------
def test_refresh_entry_non_terminal_skips_clear_block(tmp_path, monkeypatch):
    """When _is_terminal_xai_oauth_refresh_error returns False, the
    terminal-clear block is not entered — tokens are preserved and
    last_auth_error is not written."""
    hermes_home = _write_auth_store(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    entry = _make_entry()
    pool = CredentialPool(provider="xai-oauth", entries=[entry])

    def fake_refresh(access, refresh, **kwargs):
        raise AuthError(
            "transient refresh failure",
            provider="xai-oauth",
            code="xai_refresh_transient",
            relogin_required=False,
        )

    monkeypatch.setattr(auth, "refresh_xai_oauth_pure", fake_refresh)

    with pool._lock:
        pool._refresh_entry(entry, force=True)

    # Tokens must be preserved
    store = _read_auth_store(hermes_home)
    tokens = store["providers"]["xai-oauth"]["tokens"]
    assert tokens.get("access_token") == "access-1"
    assert tokens.get("refresh_token") == "refresh-1"

    # last_auth_error must NOT be written for non-terminal errors
    xai_state = store["providers"]["xai-oauth"]
    assert "last_auth_error" not in xai_state
