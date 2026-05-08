from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from schwab.client import SchwabOAuthTokens
from schwab.errors import SchwabAuthError, SchwabError
from schwab.refresh import RefreshDaemon
from schwab.token_store import StoredTokens, TokenStoreLeaseError


class _LockedStore:
    def __init__(self, store: "_MemoryStore") -> None:
        self._store = store

    def load(self) -> StoredTokens | None:
        return self._store.tokens

    def save_stored(self, tokens: StoredTokens) -> None:
        self._store.tokens = tokens
        self._store.save_count += 1


class _MemoryStore:
    def __init__(self, tokens: StoredTokens | None, *, lease_error: bool = False) -> None:
        self.tokens = tokens
        self.lease_error = lease_error
        self.save_count = 0

    @contextmanager
    def locked(self):
        if self.lease_error:
            raise TokenStoreLeaseError("busy")
        yield _LockedStore(self)


class _Client:
    def __init__(self, response: SchwabOAuthTokens | Exception) -> None:
        self.response = response
        self.calls: list[str] = []

    def __enter__(self) -> "_Client":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def refresh_access_token(self, refresh_token: str):
        self.calls.append(refresh_token)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class _Notifier:
    def __init__(self) -> None:
        self.warnings: list[int] = []

    def send_reauth_warning(self, hours_remaining: int) -> None:
        self.warnings.append(hours_remaining)


class _AuthLinkSender:
    def __init__(self) -> None:
        self.sources: list[str] = []

    def send_auth_link(self, *, source: str) -> None:
        self.sources.append(source)


def _oauth(access: str = "access", refresh: str = "refresh") -> SchwabOAuthTokens:
    return SchwabOAuthTokens(
        access_token=access,
        refresh_token=refresh,
        id_token="id",
        token_type="Bearer",
        scope="api",
        expires_in=1800,
        raw={},
    )


def _stored(*, obtained_at: datetime, refresh_obtained_at: datetime, last_warning=None) -> StoredTokens:
    return StoredTokens.from_oauth_tokens(
        _oauth(),
        obtained_at=obtained_at,
        refresh_token_obtained_at=refresh_obtained_at,
        last_warning_sent_at=last_warning,
    )


def test_refresh_daemon_noops_when_access_token_is_fresh() -> None:
    now = datetime(2026, 5, 6, 22, 10, tzinfo=UTC)
    store = _MemoryStore(_stored(obtained_at=now, refresh_obtained_at=now))
    client = _Client(_oauth("new-access"))
    notifier = _Notifier()

    rc = RefreshDaemon(store, lambda: client, notifier, now=lambda: now).run_once()

    assert rc == 0
    assert client.calls == []
    assert store.save_count == 0
    assert notifier.warnings == []


def test_refresh_daemon_refreshes_expired_access_token() -> None:
    now = datetime(2026, 5, 6, 22, 31, tzinfo=UTC)
    obtained = now - timedelta(minutes=31)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))
    client = _Client(_oauth("new-access"))

    rc = RefreshDaemon(store, lambda: client, _Notifier(), now=lambda: now).run_once()

    assert rc == 0
    assert client.calls == ["refresh"]
    assert store.tokens is not None
    assert store.tokens.access_token == "new-access"
    assert store.tokens.refresh_token_obtained_at == obtained


def test_refresh_daemon_refreshes_before_access_token_expires() -> None:
    now = datetime(2026, 5, 6, 22, 16, tzinfo=UTC)
    obtained = now - timedelta(minutes=16)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))
    client = _Client(_oauth("new-access"))

    rc = RefreshDaemon(store, lambda: client, _Notifier(), now=lambda: now).run_once()

    assert rc == 0
    assert client.calls == ["refresh"]
    assert store.tokens is not None
    assert store.tokens.access_token == "new-access"


def test_refresh_daemon_tracks_refresh_token_rotation() -> None:
    now = datetime(2026, 5, 6, 22, 31, tzinfo=UTC)
    obtained = now - timedelta(minutes=31)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))
    client = _Client(_oauth("new-access", "new-refresh"))

    rc = RefreshDaemon(store, lambda: client, _Notifier(), now=lambda: now).run_once()

    assert rc == 0
    assert store.tokens is not None
    assert store.tokens.refresh_token == "new-refresh"
    assert store.tokens.refresh_token_obtained_at == now


def test_refresh_daemon_expired_refresh_token_returns_reauth_and_warns() -> None:
    now = datetime(2026, 5, 14, 22, 0, tzinfo=UTC)
    obtained = now - timedelta(days=8)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))
    notifier = _Notifier()
    auth_link_sender = _AuthLinkSender()

    rc = RefreshDaemon(
        store,
        lambda: _Client(_oauth()),
        notifier,
        auth_link_sender=auth_link_sender,
        now=lambda: now,
    ).run_once()

    assert rc == 2
    assert notifier.warnings == [0]
    assert auth_link_sender.sources == ["schwab_token_refresh:refresh_token_expired"]
    assert store.tokens is not None
    assert store.tokens.access_token == "access"


def test_refresh_daemon_auth_failure_returns_reauth_and_warns() -> None:
    now = datetime(2026, 5, 6, 22, 31, tzinfo=UTC)
    obtained = now - timedelta(minutes=31)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))
    notifier = _Notifier()
    auth_link_sender = _AuthLinkSender()

    rc = RefreshDaemon(
        store,
        lambda: _Client(SchwabAuthError("expired")),
        notifier,
        auth_link_sender=auth_link_sender,
        now=lambda: now,
    ).run_once()

    assert rc == 2
    assert notifier.warnings == [0]
    assert auth_link_sender.sources == ["schwab_token_refresh:schwab_auth_rejected_refresh"]


def test_refresh_daemon_missing_token_store_sends_auth_link_and_exits_reauth() -> None:
    now = datetime(2026, 5, 6, 22, 0, tzinfo=UTC)
    auth_link_sender = _AuthLinkSender()

    rc = RefreshDaemon(
        _MemoryStore(None),
        lambda: _Client(_oauth()),
        _Notifier(),
        auth_link_sender=auth_link_sender,
        now=lambda: now,
    ).run_once()

    assert rc == 2
    assert auth_link_sender.sources == ["schwab_token_refresh:missing_token_store"]


def test_refresh_daemon_network_failure_is_transient_without_save() -> None:
    now = datetime(2026, 5, 6, 22, 31, tzinfo=UTC)
    obtained = now - timedelta(minutes=31)
    store = _MemoryStore(_stored(obtained_at=obtained, refresh_obtained_at=obtained))

    rc = RefreshDaemon(store, lambda: _Client(SchwabError("timeout")), _Notifier(), now=lambda: now).run_once()

    assert rc == 1
    assert store.save_count == 0


def test_refresh_daemon_warning_is_idempotent_for_recent_warning() -> None:
    now = datetime(2026, 5, 13, 21, 0, tzinfo=UTC)
    refresh_obtained = now - timedelta(days=6, hours=1)
    store = _MemoryStore(
        _stored(
            obtained_at=now,
            refresh_obtained_at=refresh_obtained,
            last_warning=now - timedelta(hours=1),
        )
    )
    notifier = _Notifier()

    rc = RefreshDaemon(store, lambda: _Client(_oauth()), notifier, now=lambda: now).run_once()

    assert rc == 0
    assert notifier.warnings == []


def test_refresh_daemon_lease_contention_is_transient() -> None:
    now = datetime(2026, 5, 6, 22, 0, tzinfo=UTC)
    store = _MemoryStore(_stored(obtained_at=now, refresh_obtained_at=now), lease_error=True)

    rc = RefreshDaemon(store, lambda: _Client(_oauth()), _Notifier(), now=lambda: now).run_once()

    assert rc == 1
