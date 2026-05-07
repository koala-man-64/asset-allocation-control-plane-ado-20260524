"""CLI entrypoint for the scheduled Schwab token refresh job."""

from __future__ import annotations

import logging
import os
import sys

from api.service.schwab_gateway import SchwabGateway
from api.service.settings import SchwabSettings
from schwab.notify_email import EmailNotifier
from schwab.pending_auth import PostgresSchwabPendingAuthorizationRepository, pending_auth_ttl_seconds_from_env
from schwab.refresh import RefreshDaemon


class _GatewayAuthLinkSender:
    def __init__(self, gateway: SchwabGateway, notifier: EmailNotifier) -> None:
        self._gateway = gateway
        self._notifier = notifier

    def send_auth_link(self, *, source: str) -> None:
        pending = self._gateway.start_connect(subject="schwab-token-refresh", source=source)
        self._notifier.send_cloud_auth_link(
            str(pending["authorize_url"]),
            expires_at=str(pending.get("state_expires_at") or ""),
        )
        self._gateway.mark_connect_email_sent(
            state=str(pending["state"]),
            email_to=self._notifier.to_address,
        )


def _auth_link_sender(notifier: EmailNotifier) -> _GatewayAuthLinkSender | None:
    dsn = str(os.environ.get("POSTGRES_DSN") or "").strip()
    pending_authorizations = PostgresSchwabPendingAuthorizationRepository(dsn) if dsn else None
    gateway = SchwabGateway(
        SchwabSettings.from_env(),
        pending_authorizations=pending_authorizations,
        pending_auth_ttl_seconds=pending_auth_ttl_seconds_from_env(),
    )
    return _GatewayAuthLinkSender(gateway, notifier)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    notifier = EmailNotifier()
    return RefreshDaemon(notifier=notifier, auth_link_sender=_auth_link_sender(notifier)).run_once()


if __name__ == "__main__":
    sys.exit(main())
