"""One-shot Schwab access-token refresh runner."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from schwab.client import SchwabClient
from schwab.config import SchwabConfig
from schwab.errors import SchwabAuthError, SchwabError, SchwabRateLimitError, SchwabServerError
from schwab.notify_email import EmailNotifier
from schwab.token_store import StoredTokens, TokenStore, TokenStoreError, TokenStoreLease, TokenStoreLeaseError
from schwab.token_policy import ACCESS_REFRESH_BUFFER_SECONDS


logger = logging.getLogger("asset-allocation.schwab.refresh")


def utcnow() -> datetime:
    return datetime.now(UTC)


class RefreshDaemon:
    def __init__(
        self,
        token_store: TokenStore | None = None,
        schwab_client_factory: Callable[[], SchwabClient] | None = None,
        notifier: EmailNotifier | None = None,
        auth_link_sender: "SchwabAuthLinkSender | None" = None,
        *,
        access_buffer_seconds: int = ACCESS_REFRESH_BUFFER_SECONDS,
        refresh_warn_hours: int = 24,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.token_store = token_store or TokenStore()
        self.schwab_client_factory = schwab_client_factory or self._default_client_factory
        self.notifier = notifier or EmailNotifier()
        self.auth_link_sender = auth_link_sender
        self.access_buffer_seconds = int(access_buffer_seconds)
        self.refresh_warn_hours = int(refresh_warn_hours)
        self.now = now

    def run_once(self) -> int:
        try:
            with self.token_store.locked() as locked:
                stored = locked.load()
                if stored is None:
                    self._send_auth_link_if_available(reason="missing_token_store")
                    self._log("reauth_required", reason="missing_token_store")
                    return 2

                current_time = self._now()
                if stored.refresh_expires_at <= current_time:
                    self._send_warning_if_due(locked, stored, hours_remaining=0, current_time=current_time)
                    self._send_auth_link_if_available(reason="refresh_token_expired")
                    self._log("reauth_required", reason="refresh_token_expired")
                    return 2

                active = stored
                if stored.access_expires_at - timedelta(seconds=self.access_buffer_seconds) <= current_time:
                    active = self._refresh_locked(locked, stored, current_time=current_time)
                    if active is None:
                        return 2
                else:
                    self._log("no_refresh_needed", access_expires_at=stored.access_expires_at)

                self._warn_if_refresh_near_expiry(locked, active, current_time=current_time)
                return 0
        except TokenStoreLeaseError as exc:
            self._log("transient_failure", reason="lease_contention", error_type=type(exc).__name__)
            return 1
        except TokenStoreError as exc:
            self._log("transient_failure", reason="token_store_error", error_type=type(exc).__name__)
            return 1
        except (SchwabRateLimitError, SchwabServerError) as exc:
            self._log("transient_failure", reason="schwab_transient", error_type=type(exc).__name__)
            return 1
        except SchwabError as exc:
            reason = "schwab_transient" if exc.status_code is None or exc.status_code >= 500 else "schwab_error"
            self._log("transient_failure", reason=reason, error_type=type(exc).__name__)
            return 1
        except Exception as exc:
            self._log("transient_failure", reason="unexpected_error", error_type=type(exc).__name__)
            return 1

    def _refresh_locked(
        self,
        locked: TokenStoreLease,
        stored: StoredTokens,
        *,
        current_time: datetime,
    ) -> StoredTokens | None:
        self._log("refresh_needed", access_expires_at=stored.access_expires_at)
        try:
            with self.schwab_client_factory() as client:
                refreshed = client.refresh_access_token(stored.refresh_token)
        except SchwabAuthError:
            self._send_warning_if_due(locked, stored, hours_remaining=0, current_time=current_time)
            self._send_auth_link_if_available(reason="schwab_auth_rejected_refresh")
            self._log("reauth_required", reason="schwab_auth_rejected_refresh")
            return None

        updated = stored.with_oauth_tokens(refreshed, obtained_at=current_time)
        locked.save_stored(updated)
        self._log(
            "refresh_succeeded",
            refresh_token_rotated=updated.refresh_token_obtained_at != stored.refresh_token_obtained_at,
            access_expires_at=updated.access_expires_at,
        )
        return updated

    def _warn_if_refresh_near_expiry(
        self,
        locked: TokenStoreLease,
        stored: StoredTokens,
        *,
        current_time: datetime,
    ) -> None:
        remaining = stored.refresh_expires_at - current_time
        if remaining > timedelta(hours=self.refresh_warn_hours):
            return
        self._send_warning_if_due(
            locked,
            stored,
            hours_remaining=max(0, math.ceil(remaining.total_seconds() / 3600)),
            current_time=current_time,
        )

    def _send_warning_if_due(
        self,
        locked: TokenStoreLease,
        stored: StoredTokens,
        *,
        hours_remaining: int,
        current_time: datetime,
    ) -> None:
        last_warning = stored.last_warning_sent_at
        if last_warning is not None and current_time - last_warning < timedelta(hours=12):
            self._log("warning_skipped", reason="recently_sent", hours_remaining=hours_remaining)
            return
        self.notifier.send_reauth_warning(hours_remaining)
        locked.save_stored(stored.with_last_warning_sent_at(current_time))
        self._log("warning_sent", hours_remaining=hours_remaining)

    def _send_auth_link_if_available(self, *, reason: str) -> None:
        if self.auth_link_sender is None:
            self._log("auth_link_skipped", reason=reason, detail="sender_not_configured")
            return
        try:
            self.auth_link_sender.send_auth_link(source=f"schwab_token_refresh:{reason}")
        except Exception as exc:
            self._log("auth_link_failed", reason=reason, error_type=type(exc).__name__)
            return
        self._log("auth_link_sent", reason=reason)

    def _now(self) -> datetime:
        value = self.now()
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _default_client_factory() -> SchwabClient:
        return SchwabClient(SchwabConfig.from_env())

    def _log(self, event: str, **fields: object) -> None:
        sanitized: dict[str, object] = {"event": event}
        for key, value in fields.items():
            if isinstance(value, datetime):
                sanitized[key] = value.astimezone(UTC).isoformat().replace("+00:00", "Z")
            else:
                sanitized[key] = value
        logger.info(json.dumps(sanitized, sort_keys=True, separators=(",", ":")))


class SchwabAuthLinkSender(Protocol):
    def send_auth_link(self, *, source: str) -> None:
        ...


__all__ = ["RefreshDaemon", "SchwabAuthLinkSender", "utcnow"]
