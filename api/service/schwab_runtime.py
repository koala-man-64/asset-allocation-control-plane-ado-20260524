"""Runtime composition helpers for Schwab integration surfaces."""

from __future__ import annotations

from api.service.schwab_gateway import SchwabGateway
from api.service.settings import ServiceSettings
from schwab.pending_auth import InMemorySchwabPendingAuthorizationRepository, PostgresSchwabPendingAuthorizationRepository


def build_schwab_gateway(settings: ServiceSettings) -> SchwabGateway:
    pending_authorizations = (
        PostgresSchwabPendingAuthorizationRepository(settings.postgres_dsn)
        if settings.postgres_dsn
        else InMemorySchwabPendingAuthorizationRepository()
    )
    return SchwabGateway(
        settings.schwab,
        pending_authorizations=pending_authorizations,
        pending_auth_ttl_seconds=settings.schwab.pending_auth_ttl_seconds,
    )


__all__ = ["build_schwab_gateway"]
