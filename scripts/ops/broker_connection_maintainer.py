"""Broker authentication/session maintenance worker."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from urllib.parse import urlparse, urlunparse

from api.service.broker_connection_maintainer import (
    BrokerConnectionAdapterRegistry,
    BrokerConnectionMaintainer,
    ETradeConnectionAdapter,
    SchwabConnectionAdapter,
    StaticCredentialConnectionAdapter,
    broker_connection_maintainer_settings_from_env,
    build_maintenance_state_store,
)
from api.service.etrade_gateway import ETradeGateway
from api.service.notification_delivery import build_notification_delivery_client
from api.service.schwab_gateway import SchwabGateway
from api.service.settings import AlpacaSettings, ETradeSettings, KalshiSettings, NotificationSettings, SchwabSettings
from core.log_redaction import install_log_redaction
from core.trade_desk_repository import TradeDeskRepository
from schwab.pending_auth import PostgresSchwabPendingAuthorizationRepository

install_log_redaction()
logger = logging.getLogger("asset-allocation.broker_connection_maintainer_cli")


def _normalize_root_prefix(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw or raw == "/":
        return ""
    return "/" + raw.strip("/")


def _origin(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("BROKER_CONNECTION_AUTH_LINK_BASE_URL must be an absolute http(s) URL.")
    return urlunparse(parsed._replace(path="", params="", query="", fragment="")).rstrip("/")


def _broker_auth_link_base_url() -> str | None:
    return _origin(os.environ.get("BROKER_CONNECTION_AUTH_LINK_BASE_URL"))


def _build_maintainer() -> tuple[BrokerConnectionMaintainer, int]:
    postgres_dsn = str(os.environ.get("POSTGRES_DSN") or "").strip()
    if not postgres_dsn:
        raise RuntimeError("POSTGRES_DSN is required for broker connection maintenance account discovery.")

    api_public_base_url = _broker_auth_link_base_url()
    api_root_prefix = _normalize_root_prefix(os.environ.get("API_ROOT_PREFIX"))
    etrade_settings = ETradeSettings.from_env(
        api_root_prefix=api_root_prefix,
        api_public_base_url=api_public_base_url,
    )
    schwab_settings = SchwabSettings.from_env(
        api_root_prefix=api_root_prefix,
        api_public_base_url=api_public_base_url,
    )
    alpaca_settings = AlpacaSettings.from_env()
    kalshi_settings = KalshiSettings.from_env()
    notification_settings = NotificationSettings.from_env(api_public_base_url=api_public_base_url)
    maintainer_settings = broker_connection_maintainer_settings_from_env(
        api_public_base_url=api_public_base_url,
        notifications_app_base_url=notification_settings.app_base_url,
    )

    etrade_gateway = ETradeGateway(etrade_settings)
    schwab_gateway = SchwabGateway(
        schwab_settings,
        pending_authorizations=PostgresSchwabPendingAuthorizationRepository(postgres_dsn),
        pending_auth_ttl_seconds=schwab_settings.pending_auth_ttl_seconds,
    )
    registry = BrokerConnectionAdapterRegistry(
        [
            ETradeConnectionAdapter(
                etrade_gateway,
                refresh_window_seconds=maintainer_settings.refresh_window_seconds,
            ),
            SchwabConnectionAdapter(
                schwab_gateway,
                refresh_window_seconds=maintainer_settings.refresh_window_seconds,
            ),
            StaticCredentialConnectionAdapter(
                provider_slug="alpaca",
                configured_by_environment={
                    "paper": alpaca_settings.paper_configured,
                    "live": alpaca_settings.live_configured,
                },
            ),
            StaticCredentialConnectionAdapter(
                provider_slug="kalshi",
                configured_by_environment={
                    "paper": kalshi_settings.demo_configured,
                    "demo": kalshi_settings.demo_configured,
                    "live": kalshi_settings.live_configured,
                },
            ),
        ]
    )
    maintainer = BrokerConnectionMaintainer(
        repository=TradeDeskRepository(postgres_dsn),
        registry=registry,
        state_store=build_maintenance_state_store(maintainer_settings),
        notifier=build_notification_delivery_client(notification_settings),
        settings=maintainer_settings,
    )
    return maintainer, maintainer_settings.interval_seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maintain configured broker authentication sessions.")
    parser.add_argument("--once", action="store_true", help="Run one maintenance cycle and exit.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, str(os.environ.get("LOG_LEVEL") or "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    maintainer, interval_seconds = _build_maintainer()
    stopping = False

    def _stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    while not stopping:
        outcomes = maintainer.run_once()
        logger.info("broker_connection_maintainer_cycle outcomes=%s", [outcome.status for outcome in outcomes])
        if args.once:
            break
        time.sleep(interval_seconds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
