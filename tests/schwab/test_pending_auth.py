from __future__ import annotations

from datetime import UTC, datetime, timedelta

from schwab.pending_auth import InMemorySchwabPendingAuthorizationRepository


def _now() -> datetime:
    return datetime(2026, 5, 7, 12, 0, tzinfo=UTC)


def test_pending_auth_repository_enforces_one_active_request() -> None:
    repo = InMemorySchwabPendingAuthorizationRepository()
    first = repo.create_or_return_active(
        state="state-1",
        subject="user-1",
        source="account_operations",
        callback_url="https://callback.example/api/providers/schwab/connect/callback",
        authorize_url="https://schwab.example/authorize-1",
        now=_now(),
        ttl=timedelta(seconds=600),
    )
    second = repo.create_or_return_active(
        state="state-2",
        subject="user-2",
        source="refresh_job",
        callback_url="https://callback.example/api/providers/schwab/connect/callback",
        authorize_url="https://schwab.example/authorize-2",
        now=_now() + timedelta(seconds=5),
        ttl=timedelta(seconds=600),
    )

    assert second.state == first.state
    assert second.authorize_url == first.authorize_url


def test_pending_auth_repository_expires_and_consumes_once() -> None:
    repo = InMemorySchwabPendingAuthorizationRepository()
    pending = repo.create_or_return_active(
        state="state-1",
        subject="user-1",
        source="account_operations",
        callback_url=None,
        authorize_url="https://schwab.example/authorize",
        now=_now(),
        ttl=timedelta(seconds=60),
    )

    consumed = repo.consume(state=pending.state, now=_now() + timedelta(seconds=10))

    assert consumed is not None
    assert consumed.status == "completed"
    assert repo.consume(state=pending.state, now=_now() + timedelta(seconds=11)) is None
    assert repo.get_active(now=_now() + timedelta(seconds=11)) is None


def test_pending_auth_repository_expires_before_reuse() -> None:
    repo = InMemorySchwabPendingAuthorizationRepository()
    repo.create_or_return_active(
        state="state-1",
        subject="user-1",
        source="account_operations",
        callback_url=None,
        authorize_url="https://schwab.example/authorize-1",
        now=_now(),
        ttl=timedelta(seconds=60),
    )

    second = repo.create_or_return_active(
        state="state-2",
        subject="user-2",
        source="refresh_job",
        callback_url=None,
        authorize_url="https://schwab.example/authorize-2",
        now=_now() + timedelta(seconds=61),
        ttl=timedelta(seconds=60),
    )

    assert second.state == "state-2"
    assert repo.get_pending_by_state(state="state-1", now=_now() + timedelta(seconds=61)) is None


def test_pending_auth_repository_tracks_email_metadata() -> None:
    repo = InMemorySchwabPendingAuthorizationRepository()
    pending = repo.create_or_return_active(
        state="state-1",
        subject=None,
        source="refresh_job",
        callback_url=None,
        authorize_url="https://schwab.example/authorize",
        now=_now(),
        ttl=timedelta(seconds=600),
    )

    repo.mark_email_sent(state=pending.state, email_to="operator@example.com", now=_now() + timedelta(seconds=1))

    active = repo.get_active(now=_now() + timedelta(seconds=2))
    assert active is not None
    assert active.email_to == "operator@example.com"
    assert active.email_sent_count == 1
    assert active.email_sent_at == _now() + timedelta(seconds=1)
