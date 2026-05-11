from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from asset_allocation_contracts.broker_accounts import BrokerAccountConfiguration, BrokerTradingPolicy
from asset_allocation_contracts.trade_desk import (
    TradeAccountDetail,
    TradeAccountListResponse,
    TradeBlotterResponse,
    TradeDeskAuditEvent,
    TradeOrder,
    TradeOrderCancelRequest,
    TradeOrderCancelResponse,
    TradeOrderHistoryResponse,
    TradeOrderPlaceRequest,
    TradeOrderPlaceResponse,
    TradeOrderPreviewRequest,
    TradeOrderPreviewResponse,
    TradePositionListResponse,
    TradeRiskCheck,
)

from alpaca import AlpacaAmbiguousWriteError, AlpacaError
from api.service.alpaca_gateway import AlpacaGateway
from api.service.settings import TradeDeskSettings
from core.broker_account_configuration_repository import BrokerAccountConfigurationRepository
from core.trade_desk_repository import TradeDeskRepository, new_trade_id, stable_hash, utc_now

_TERMINAL_STATUSES = {"filled", "cancelled", "rejected", "expired"}


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class _NoopBrokerAccountConfigurationRepository:
    def get_configuration(self, account_id: str) -> BrokerAccountConfiguration | None:
        return None


class TradeDeskError(RuntimeError):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class TradeDeskService:
    def __init__(
        self,
        repository: TradeDeskRepository,
        settings: TradeDeskSettings,
        confirmation_release_required_roles: list[str] | None = None,
        configuration_repository: BrokerAccountConfigurationRepository | None = None,
        alpaca_gateway: AlpacaGateway | None = None,
    ) -> None:
        self._repo = repository
        self._settings = settings
        self._alpaca_gateway = alpaca_gateway
        if configuration_repository is not None:
            self._configuration_repo = configuration_repository
        elif hasattr(repository, "dsn"):
            self._configuration_repo = BrokerAccountConfigurationRepository(repository.dsn)
        else:
            self._configuration_repo = _NoopBrokerAccountConfigurationRepository()
        self._confirmation_release_required_roles = confirmation_release_required_roles or []

    def list_accounts(self) -> TradeAccountListResponse:
        response = self._repo.list_accounts()
        allowlist = {account_id.strip() for account_id in self._settings.account_allowlist if account_id.strip()}
        if not allowlist:
            return response
        return response.model_copy(
            update={"accounts": [account for account in response.accounts if account.accountId in allowlist]}
        )

    def get_account(self, account_id: str) -> TradeAccountDetail:
        record = self._repo.get_account_record(account_id)
        if record is None:
            raise TradeDeskError(404, f"Trade account '{account_id}' not found.")
        events = self._repo.list_audit_events(account_id, limit=25).events
        return record.detail.model_copy(update={"recentAuditEvents": events})

    def list_positions(self, account_id: str) -> TradePositionListResponse:
        try:
            return self._repo.list_positions(account_id)
        except LookupError as exc:
            raise TradeDeskError(404, str(exc)) from exc

    def list_orders(self, account_id: str) -> TradeOrderHistoryResponse:
        try:
            return self._repo.list_orders(account_id)
        except LookupError as exc:
            raise TradeDeskError(404, str(exc)) from exc

    def list_history(self, account_id: str) -> TradeOrderHistoryResponse:
        try:
            return self._repo.list_history(account_id)
        except LookupError as exc:
            raise TradeDeskError(404, str(exc)) from exc

    def list_activity(self, account_id: str, *, days: int = 90) -> TradeBlotterResponse:
        try:
            since = utc_now() - timedelta(days=max(1, min(int(days), 366)))
            return self._repo.list_activity(account_id, since=since)
        except LookupError as exc:
            raise TradeDeskError(404, str(exc)) from exc

    def list_activities(self, account_id: str) -> TradeBlotterResponse:
        return self.list_activity(account_id)

    def preview_order(
        self,
        account_id: str,
        payload: TradeOrderPreviewRequest,
        *,
        actor: str | None,
        granted_roles: list[str] | None = None,
    ) -> TradeOrderPreviewResponse:
        self._validate_path_account(account_id, payload.accountId)
        if payload.source != "manual":
            raise TradeDeskError(400, "Only manual trade desk orders can be previewed on this endpoint.")

        record = self._account_record(account_id)
        configuration = self._configuration(account_id)
        checks = self._risk_checks(record.account, payload, configuration=configuration)
        blocked = any(check.blocking for check in checks)
        now = utc_now()
        preview_id = new_trade_id("preview")
        order_hash = self._order_hash(payload)
        policy_version = configuration.configurationVersion if configuration is not None else None
        confirmation_required = payload.environment == "live" or bool(
            configuration and configuration.effectivePolicy.requireOrderConfirmation
        )
        confirmation_token = (
            self._confirmation_token(preview_id, order_hash, policy_version)
            if confirmation_required
            else None
        )
        order = self._build_order(
            order_id=preview_id,
            payload=payload,
            provider=record.account.provider,
            status="previewed",
            provider_order_id=None,
            risk_checks=checks,
            reconciliation_required=False,
            created_at=now,
        )
        estimated_cost = self._estimated_notional(payload)
        response = TradeOrderPreviewResponse(
            previewId=preview_id,
            accountId=account_id,
            provider=record.account.provider,
            environment=payload.environment,
            order=order,
            generatedAt=now,
            expiresAt=now + timedelta(minutes=5),
            estimatedCost=estimated_cost,
            cashAfter=None if estimated_cost is None else record.account.cash - estimated_cost,
            buyingPowerAfter=None if estimated_cost is None else record.account.buyingPower - estimated_cost,
            riskChecks=checks,
            warnings=[check.message for check in checks if check.status == "warning" and check.message],
            blocked=blocked,
            blockReason=self._blocking_message(checks),
            freshness=record.account.freshness,
            projectedPolicy=configuration.effectivePolicy if configuration is not None else None,
            policyVersion=policy_version,
            confirmationRequired=confirmation_required,
            orderHash=order_hash,
            confirmationToken=confirmation_token,
        )
        self._repo.save_order(
            order,
            request_payload={
                **payload.model_dump(mode="json"),
                "approval": {
                    "previewActor": actor,
                    "previewedAt": now.isoformat(),
                    "approvalMode": "oidc" if actor else "unknown",
                },
            },
            response_payload=response.model_dump(mode="json"),
            request_hash=stable_hash(payload.model_dump(mode="json")),
        )
        self._audit(
            account_id=account_id,
            provider=record.account.provider,
            environment=payload.environment,
            event_type="preview",
            severity="critical" if blocked else "info",
            actor=actor,
            order_id=order.orderId,
            client_request_id=payload.clientRequestId,
            idempotency_key=None,
            preview_id=preview_id,
            granted_roles=granted_roles or [],
            status_before=None,
            status_after=order.status,
            summary="Preview blocked by risk checks." if blocked else "Manual order preview generated.",
            details={
                "blocked": blocked,
                "riskChecks": [check.model_dump(mode="json") for check in checks],
                "policyVersion": policy_version,
                "confirmationRequired": confirmation_required,
                "orderHash": order_hash,
            },
        )
        return response

    def place_order(
        self,
        account_id: str,
        payload: TradeOrderPlaceRequest,
        *,
        actor: str | None,
        granted_roles: list[str] | None = None,
    ) -> TradeOrderPlaceResponse:
        self._validate_path_account(account_id, payload.accountId)
        if payload.source != "manual":
            raise TradeDeskError(400, "Synthetic or system-generated proposals are not executable on this endpoint.")

        request_payload = payload.model_dump(mode="json")
        request_hash = stable_hash(request_payload)
        existing = self._repo.get_idempotency(account_id, "place", payload.idempotencyKey)
        if existing is not None:
            if existing.requestHash != request_hash:
                raise TradeDeskError(409, "Idempotency key was already used for a different place-order request.")
            response = TradeOrderPlaceResponse.model_validate(existing.responsePayload)
            return response.model_copy(update={"replayed": True})

        record = self._account_record(account_id)
        configuration = self._configuration(account_id)
        checks = self._risk_checks(record.account, payload, configuration=configuration)
        policy_version = configuration.configurationVersion if configuration is not None else None
        confirmation_required = payload.environment == "live" or bool(
            configuration and configuration.effectivePolicy.requireOrderConfirmation
        )
        order_hash = self._order_hash(payload)
        confirmation_token = (
            self._confirmation_token(payload.previewId, order_hash, policy_version)
            if confirmation_required
            else None
        )
        confirmation_check = self._confirmation_check(
            payload=payload,
            configuration=configuration,
            granted_roles=granted_roles or [],
            expected_order_hash=order_hash,
            expected_confirmation_token=confirmation_token,
        )
        if confirmation_check is not None:
            checks.append(confirmation_check)
        checks.extend(
            self._live_submit_checks(
                account_id=account_id,
                payload=payload,
                actor=actor,
                granted_roles=granted_roles or [],
            )
        )
        gate_check = self._execution_gate_check(record.account.accountId, record.account.provider, payload.environment)
        if gate_check is not None:
            checks.append(gate_check)

        blocked = any(check.blocking for check in checks)
        now = utc_now()
        status = "rejected" if blocked else "accepted"
        provider_order_id = None
        raw_provider_status = None
        reconciliation_required = False
        submitted = not blocked
        message = self._blocking_message(checks) if blocked else "Order accepted by trade desk execution gate."
        if not blocked and record.account.provider == "alpaca":
            try:
                provider_order = self._alpaca_gateway.submit_order(  # type: ignore[union-attr]
                    environment=payload.environment,
                    order=self._alpaca_order_payload(payload),
                    subject=actor,
                )
                provider_order_id = self._provider_value(provider_order, "id")
                raw_provider_status = self._provider_value(provider_order, "status")
                status = self._provider_order_status(raw_provider_status)
                message = "Order submitted to Alpaca provider."
            except AlpacaAmbiguousWriteError as exc:
                status = "unknown_reconcile_required"
                reconciliation_required = True
                submitted = False
                message = (
                    "Alpaca provider submit state is unknown after a write failure; reconciliation is required."
                )
                raw_provider_status = exc.code
            except AlpacaError as exc:
                raise TradeDeskError(502, f"Alpaca provider submit failed: {exc}") from exc
        elif not blocked:
            provider_order_id = new_trade_id(f"{record.account.provider}-paper")
        order = self._build_order(
            order_id=new_trade_id("order"),
            payload=payload,
            provider=record.account.provider,
            status=status,
            provider_order_id=provider_order_id,
            risk_checks=checks,
            reconciliation_required=reconciliation_required,
            created_at=now,
            raw_provider_status=raw_provider_status,
        )
        response = TradeOrderPlaceResponse(
            order=order,
            submitted=submitted,
            replayed=False,
            reconciliationRequired=reconciliation_required,
            auditEventId=None,
            message=message,
            confirmationRequired=confirmation_required,
            policyVersion=policy_version,
        )
        response_payload = response.model_dump(mode="json")
        self._repo.save_order(
            order,
            request_payload=request_payload,
            response_payload=response_payload,
            request_hash=request_hash,
        )
        self._repo.save_idempotency(
            account_id=account_id,
            action="place",
            idempotency_key=payload.idempotencyKey,
            request_hash=request_hash,
            actor=actor,
            response_payload=response_payload,
            provider_order_id=provider_order_id,
        )
        self._audit(
            account_id=account_id,
            provider=record.account.provider,
            environment=payload.environment,
            event_type="reconcile" if reconciliation_required else "submit" if not blocked else "system_block",
            severity="critical" if blocked or reconciliation_required else "info",
            actor=actor,
            order_id=order.orderId,
            client_request_id=payload.clientRequestId,
            idempotency_key=payload.idempotencyKey,
            preview_id=payload.previewId,
            confirmation_token_id=(payload.confirmationToken if confirmation_required else None),
            granted_roles=granted_roles or [],
            status_before="previewed",
            status_after=order.status,
            summary=response.message or "",
            details={
                "submitted": response.submitted,
                "reconciliationRequired": response.reconciliationRequired,
                "rawProviderStatus": raw_provider_status,
                "riskChecks": [check.model_dump(mode="json") for check in checks],
                "policyVersion": policy_version,
                "confirmationRequired": confirmation_required,
                "orderHash": order_hash,
            },
        )
        return response

    def cancel_order(
        self,
        account_id: str,
        order_id: str,
        payload: TradeOrderCancelRequest,
        *,
        actor: str | None,
        granted_roles: list[str] | None = None,
    ) -> TradeOrderCancelResponse:
        self._validate_path_account(account_id, payload.accountId)
        self._validate_path_account(order_id, payload.orderId)
        request_payload = payload.model_dump(mode="json")
        request_hash = stable_hash(request_payload)
        existing = self._repo.get_idempotency(account_id, "cancel", payload.idempotencyKey)
        if existing is not None:
            if existing.requestHash != request_hash:
                raise TradeDeskError(409, "Idempotency key was already used for a different cancel-order request.")
            response = TradeOrderCancelResponse.model_validate(existing.responsePayload)
            return response.model_copy(update={"replayed": True})

        record = self._account_record(account_id)
        existing_order = self._repo.get_order(account_id, order_id)
        if existing_order is None:
            raise TradeDeskError(404, f"Trade order '{order_id}' not found.")

        checks: list[TradeRiskCheck] = []
        if not record.account.capabilities.canCancel:
            checks.append(self._fail_check("cancel_capability", "Cancel capability", "Account does not allow cancels."))
        if existing_order.status in _TERMINAL_STATUSES:
            checks.append(
                self._fail_check(
                    "terminal_order",
                    "Terminal order state",
                    f"Order is already {existing_order.status} and cannot be cancelled.",
                )
            )
        checks.extend(
            self._live_cancel_checks(
                existing_order=existing_order,
                actor=actor,
                granted_roles=granted_roles or [],
            )
        )
        if record.account.provider == "alpaca" and not existing_order.providerOrderId:
            checks.append(
                self._fail_check(
                    "provider_order_id_missing",
                    "Provider order id",
                    "Alpaca cancel requires a provider order id on the stored trade order.",
                )
            )
        gate_check = self._execution_gate_check(record.account.accountId, record.account.provider, record.account.environment)
        if gate_check is not None:
            checks.append(gate_check)

        blocked = any(check.blocking for check in checks)
        status = "rejected" if blocked else "cancel_pending"
        reconciliation_required = False
        cancel_accepted = not blocked
        message = self._blocking_message(checks) if blocked else "Cancel accepted by trade desk execution gate."
        raw_provider_status = getattr(existing_order, "rawProviderStatus", None)
        if not blocked and record.account.provider == "alpaca":
            try:
                self._alpaca_gateway.cancel_order(  # type: ignore[union-attr]
                    environment=record.account.environment,
                    order_id=str(existing_order.providerOrderId),
                    subject=actor,
                )
                message = "Cancel submitted to Alpaca provider."
            except AlpacaAmbiguousWriteError as exc:
                status = "unknown_reconcile_required"
                reconciliation_required = True
                cancel_accepted = False
                message = (
                    "Alpaca provider cancel state is unknown after a write failure; reconciliation is required."
                )
                raw_provider_status = exc.code
            except AlpacaError as exc:
                raise TradeDeskError(502, f"Alpaca provider cancel failed: {exc}") from exc
        updated_order = existing_order.model_copy(
            update={
                "status": status,
                "riskChecks": [*existing_order.riskChecks, *checks],
                "updatedAt": utc_now(),
                "statusReason": f"Provider status: {raw_provider_status}" if raw_provider_status else existing_order.statusReason,
                "reconciliationRequired": existing_order.reconciliationRequired or reconciliation_required,
            }
        )
        response = TradeOrderCancelResponse(
            order=updated_order,
            cancelAccepted=cancel_accepted,
            replayed=False,
            reconciliationRequired=reconciliation_required,
            message=message,
        )
        response_payload = response.model_dump(mode="json")
        self._repo.save_order(
            updated_order,
            request_payload=request_payload,
            response_payload=response_payload,
            request_hash=request_hash,
        )
        self._repo.save_idempotency(
            account_id=account_id,
            action="cancel",
            idempotency_key=payload.idempotencyKey,
            request_hash=request_hash,
            actor=actor,
            response_payload=response_payload,
            provider_order_id=updated_order.providerOrderId,
        )
        self._audit(
            account_id=account_id,
            provider=record.account.provider,
            environment=record.account.environment,
            event_type="reconcile" if reconciliation_required else "cancel" if not blocked else "system_block",
            severity="critical" if blocked or reconciliation_required else "info",
            actor=actor,
            order_id=order_id,
            client_request_id=payload.clientRequestId,
            idempotency_key=payload.idempotencyKey,
            granted_roles=granted_roles or [],
            status_before=existing_order.status,
            status_after=updated_order.status,
            summary=response.message or "",
            details={
                "cancelAccepted": response.cancelAccepted,
                "reconciliationRequired": response.reconciliationRequired,
                "rawProviderStatus": raw_provider_status,
                "riskChecks": [check.model_dump(mode="json") for check in checks],
            },
        )
        return response

    def _account_record(self, account_id: str):
        record = self._repo.get_account_record(account_id)
        if record is None:
            raise TradeDeskError(404, f"Trade account '{account_id}' not found.")
        allowlist = {value.strip() for value in self._settings.account_allowlist if value.strip()}
        if allowlist and account_id not in allowlist:
            raise TradeDeskError(403, f"Trade account '{account_id}' is not allowlisted for trade desk access.")
        return record

    def _risk_checks(
        self,
        account,
        payload: TradeOrderPreviewRequest,
        *,
        configuration: BrokerAccountConfiguration | None,
    ) -> list[TradeRiskCheck]:
        checks: list[TradeRiskCheck] = []
        if payload.environment != account.environment:
            checks.append(
                self._fail_check(
                    "environment_mismatch",
                    "Environment match",
                    f"Request environment {payload.environment} does not match account environment {account.environment}.",
                )
            )
        if account.readiness != "ready":
            checks.append(
                self._fail_check(
                    "account_readiness",
                    "Account readiness",
                    account.readinessReason or "Account is not ready for trading.",
                )
            )
        if account.killSwitchActive:
            checks.append(self._fail_check("account_kill_switch", "Account kill switch", "Account kill switch is active."))
        preview_gate_check = self._preview_gate_check(account.accountId, account.provider, payload.environment)
        if preview_gate_check is not None:
            checks.append(preview_gate_check)
        if not account.capabilities.canPreview:
            checks.append(self._fail_check("preview_capability", "Preview capability", "Account cannot preview orders."))
        if payload.environment == "paper" and not account.capabilities.canSubmitPaper:
            checks.append(self._fail_check("paper_capability", "Paper trading", "Account cannot submit paper orders."))
        if payload.environment == "sandbox" and not account.capabilities.canSubmitSandbox:
            checks.append(self._fail_check("sandbox_capability", "Sandbox trading", "Account cannot submit sandbox orders."))
        if payload.environment == "live" and not account.capabilities.canSubmitLive:
            checks.append(self._fail_check("live_capability", "Live trading", "Account cannot submit live orders."))
        if payload.orderType == "market" and not account.capabilities.supportsMarketOrders:
            checks.append(self._fail_check("market_order_support", "Market orders", "Account does not support market orders."))
        if payload.orderType == "limit" and not account.capabilities.supportsLimitOrders:
            checks.append(self._fail_check("limit_order_support", "Limit orders", "Account does not support limit orders."))
        if payload.orderType in {"stop", "stop_limit"} and not account.capabilities.supportsStopOrders:
            checks.append(self._fail_check("stop_order_support", "Stop orders", "Account does not support stop orders."))
        if payload.notional is not None and not account.capabilities.supportsNotionalOrders:
            checks.append(self._fail_check("notional_order_support", "Notional orders", "Account does not support notional orders."))
        if payload.quantity is not None and payload.quantity % 1 != 0 and not account.capabilities.supportsFractionalQuantity:
            checks.append(
                self._fail_check("fractional_quantity_support", "Fractional quantity", "Account does not support fractional quantities.")
            )
        if payload.assetClass == "option":
            checks.append(
                self._fail_check(
                    "option_research_only",
                    "Options research-only gate",
                    "Options are research-only in v1; paper and live order submission are blocked.",
                )
            )
            if payload.notional is not None:
                checks.append(
                    self._fail_check(
                        "option_notional_order_support",
                        "Option notional orders",
                        "Options contracts require whole-contract quantity; notional option orders are blocked.",
                    )
                )
        checks.extend(self._freshness_checks(account.freshness))
        estimated_notional = self._estimated_notional(payload)
        if estimated_notional is not None:
            max_notional = self._settings.max_order_notional
            if estimated_notional > max_notional:
                checks.append(
                    self._fail_check(
                        "max_order_notional",
                        "Maximum order notional",
                        f"Estimated notional {estimated_notional:.2f} exceeds max order notional {max_notional:.2f}.",
                    )
                )
            if payload.side == "buy" and estimated_notional > account.buyingPower:
                checks.append(
                    self._fail_check(
                        "buying_power",
                        "Buying power",
                        "Estimated buy notional exceeds current buying power.",
                    )
                )
        elif payload.orderType == "market":
            checks.append(
                TradeRiskCheck(
                    checkId="estimated_notional_unknown",
                    code="estimated_notional_unknown",
                    label="Estimated notional",
                    status="warning",
                    severity="warning",
                    blocking=False,
                    message="Market order notional is unknown until priced by the provider.",
                )
            )
        checks.extend(self._policy_checks(account.accountId, account, payload, configuration=configuration))
        return checks

    def _freshness_checks(self, freshness) -> list[TradeRiskCheck]:
        checks: list[TradeRiskCheck] = []
        for field_name, label in (
            ("balancesState", "Cash and buying power freshness"),
            ("positionsState", "Position freshness"),
            ("ordersState", "Open order freshness"),
        ):
            state = getattr(freshness, field_name)
            if state != "fresh":
                checks.append(
                    self._fail_check(
                        field_name,
                        label,
                        freshness.staleReason or f"{label} is {state}; refresh before submitting orders.",
                    )
                )
                continue
            timestamp_name = {
                "balancesState": "balancesAsOf",
                "positionsState": "positionsAsOf",
                "ordersState": "ordersAsOf",
            }[field_name]
            as_of = getattr(freshness, timestamp_name)
            if as_of is None:
                checks.append(
                    self._fail_check(
                        timestamp_name,
                        label,
                        f"{label} timestamp is unknown; refresh before submitting orders.",
                    )
                )
                continue
            max_age_seconds = int(freshness.maxAgeSeconds or self._settings.data_max_age_seconds)
            if utc_now() - _aware_utc(as_of) > timedelta(seconds=max_age_seconds):
                checks.append(
                    self._fail_check(
                        timestamp_name,
                        label,
                        f"{label} is older than {max_age_seconds} seconds; refresh before submitting orders.",
                    )
                )
        return checks

    def _preview_gate_check(self, account_id: str, provider: str, environment: str) -> TradeRiskCheck | None:
        if self._settings.global_kill_switch:
            return self._fail_check("global_kill_switch", "Global kill switch", "Global trade desk kill switch is active.")
        if provider in set(self._settings.provider_kill_switches):
            return self._fail_check("provider_kill_switch", "Provider kill switch", f"{provider} trading is disabled.")
        if account_id in set(self._settings.account_kill_switches):
            return self._fail_check("account_kill_switch", "Account kill switch", "Account kill switch is active.")
        if environment == "live" and self._settings.live_kill_switch:
            return self._fail_check("live_kill_switch", "Live kill switch", "Live trading kill switch is active.")
        return None

    def _execution_gate_check(self, account_id: str, provider: str, environment: str) -> TradeRiskCheck | None:
        if self._settings.global_kill_switch:
            return self._fail_check("global_kill_switch", "Global kill switch", "Global trade desk kill switch is active.")
        if provider in set(self._settings.provider_kill_switches):
            return self._fail_check("provider_kill_switch", "Provider kill switch", f"{provider} trading is disabled.")
        if account_id in set(self._settings.account_kill_switches):
            return self._fail_check("account_kill_switch", "Account kill switch", "Account kill switch is active.")
        if environment == "paper" and not self._settings.paper_execution_enabled:
            return self._fail_check("paper_execution_gate", "Paper execution gate", "Paper execution is disabled.")
        if environment == "sandbox" and not self._settings.sandbox_execution_enabled:
            return self._fail_check("sandbox_execution_gate", "Sandbox execution gate", "Sandbox execution is disabled.")
        if environment == "live":
            if self._settings.live_kill_switch:
                return self._fail_check("live_kill_switch", "Live kill switch", "Live trading kill switch is active.")
            if not self._settings.live_execution_enabled:
                return self._fail_check("live_execution_gate", "Live execution gate", "Live execution is disabled.")
            if account_id not in set(self._settings.live_account_allowlist):
                return self._fail_check("live_account_allowlist", "Live account allowlist", "Account is not allowlisted for live trading.")
        if provider == "alpaca":
            if self._alpaca_gateway is None:
                return self._fail_check(
                    "alpaca_gateway_unavailable",
                    "Alpaca provider gateway",
                    "Alpaca provider gateway is not initialized.",
                )
            return None
        if not self._settings.simulated_execution_enabled:
            return self._fail_check(
                "provider_submission_gate",
                "Provider submission gate",
                "Provider submission is disabled; enable simulated or provider-backed execution before submitting.",
            )
        return None

    def _live_submit_checks(
        self,
        *,
        account_id: str,
        payload: TradeOrderPlaceRequest,
        actor: str | None,
        granted_roles: list[str],
    ) -> list[TradeRiskCheck]:
        if payload.environment != "live":
            return []
        checks = self._live_identity_and_role_checks(
            actor=actor,
            granted_roles=granted_roles,
            action_label="Live submit approval",
        )
        preview_payload = (
            self._repo.get_order_request_payload(account_id, payload.previewId)
            if hasattr(self._repo, "get_order_request_payload")
            else {}
        )
        preview_actor = str((_as_mapping(preview_payload.get("approval")).get("previewActor") if preview_payload else "") or "").strip()
        if not preview_actor:
            checks.append(
                self._fail_check(
                    "live_preview_actor_required",
                    "Live preview approval separation",
                    "Live orders require a recorded OIDC preview actor; re-preview before submitting.",
                )
            )
        elif actor and preview_actor == actor:
            checks.append(
                self._fail_check(
                    "live_self_approval",
                    "Live approval separation",
                    "Live orders require a different OIDC actor to release the preview.",
                )
            )
        if not payload.confirmationToken:
            checks.append(
                self._fail_check(
                    "live_confirmation_token_required",
                    "Live confirmation token",
                    "Live orders require a confirmation token from the approved preview.",
                )
            )
        else:
            expected_token = self._confirmation_token(payload.previewId, self._order_hash(payload), payload.policyVersion)
            if payload.confirmationToken != expected_token:
                checks.append(
                    self._fail_check(
                        "live_confirmation_token_stale",
                        "Live confirmation token",
                        "Live confirmation token is missing or stale; re-preview before submitting.",
                    )
                )
        return checks

    def _live_cancel_checks(
        self,
        *,
        existing_order: TradeOrder,
        actor: str | None,
        granted_roles: list[str],
    ) -> list[TradeRiskCheck]:
        if existing_order.environment != "live":
            return []
        return self._live_identity_and_role_checks(
            actor=actor,
            granted_roles=granted_roles,
            action_label="Live cancel approval",
        )

    def _live_identity_and_role_checks(
        self,
        *,
        actor: str | None,
        granted_roles: list[str],
        action_label: str,
    ) -> list[TradeRiskCheck]:
        checks: list[TradeRiskCheck] = []
        if not actor or actor.startswith("magic-link:"):
            checks.append(
                self._fail_check(
                    "live_oidc_required",
                    action_label,
                    "Live writes require an authenticated OIDC actor; magic-link approval cannot release live trades.",
                )
            )
        granted = set(granted_roles)
        missing_roles = [
            role
            for role in [*self._settings.live_required_roles, *self._confirmation_release_required_roles]
            if role not in granted
        ]
        if missing_roles:
            checks.append(
                self._fail_check(
                    "live_release_roles",
                    action_label,
                    f"Missing required live release roles: {', '.join(missing_roles)}.",
                )
            )
        return checks

    def _build_order(
        self,
        *,
        order_id: str,
        payload: TradeOrderPreviewRequest,
        provider: str,
        status: str,
        provider_order_id: str | None,
        risk_checks: list[TradeRiskCheck],
        reconciliation_required: bool,
        created_at: datetime,
        raw_provider_status: str | None = None,
    ) -> TradeOrder:
        estimated_notional = self._estimated_notional(payload)
        return TradeOrder(
            orderId=order_id,
            accountId=payload.accountId,
            provider=provider,
            environment=payload.environment,
            status=status,
            symbol=payload.symbol,
            side=payload.side,
            orderType=payload.orderType,
            timeInForce=payload.timeInForce,
            assetClass=payload.assetClass,
            providerInstrumentId=payload.providerInstrumentId,
            instrumentName=payload.instrumentName,
            outcomeSide=payload.outcomeSide,
            clientRequestId=payload.clientRequestId,
            idempotencyKey=getattr(payload, "idempotencyKey", None),
            providerOrderId=provider_order_id,
            quantity=payload.quantity,
            notional=payload.notional,
            limitPrice=payload.limitPrice,
            stopPrice=payload.stopPrice,
            estimatedNotional=estimated_notional,
            submittedAt=created_at if status in {"submitted", "accepted", "partially_filled", "filled"} else None,
            acceptedAt=created_at if status in {"accepted", "partially_filled", "filled"} else None,
            statusReason=f"Provider status: {raw_provider_status}" if raw_provider_status else None,
            createdAt=created_at,
            updatedAt=created_at,
            riskChecks=risk_checks,
            reconciliationRequired=reconciliation_required,
        )

    def _configuration(self, account_id: str) -> BrokerAccountConfiguration | None:
        return self._configuration_repo.get_configuration(account_id)

    def _policy_checks(
        self,
        account_id: str,
        account,
        payload: TradeOrderPreviewRequest,
        *,
        configuration: BrokerAccountConfiguration | None,
    ) -> list[TradeRiskCheck]:
        if configuration is None:
            return []

        policy = configuration.effectivePolicy
        checks: list[TradeRiskCheck] = []
        existing_position = self._has_existing_position(account_id, payload.symbol)
        opening_order = not existing_position

        if opening_order:
            desired_side = "long" if payload.side == "buy" else "short"
            if desired_side not in set(policy.allowedSides):
                checks.append(
                    self._fail_check(
                        "account_policy_side",
                        "Allowed side",
                        f"{desired_side.title()} opening orders are not allowed for this account.",
                    )
                )
            if payload.assetClass == "option" and "option" not in set(policy.allowedAssetClasses):
                checks.append(
                    self._fail_check(
                        "account_policy_asset_class",
                        "Allowed asset classes",
                        "Option opening orders are not allowed for this account.",
                    )
                )
            if payload.assetClass != "option" and "equity" not in set(policy.allowedAssetClasses):
                checks.append(
                    self._fail_check(
                        "account_policy_asset_class",
                        "Allowed asset classes",
                        "Equity opening orders are not allowed for this account.",
                    )
                )
            if policy.maxOpenPositions is not None:
                projected_open_positions = int(account.positionCount) + int(account.openOrderCount) + 1
                if projected_open_positions > policy.maxOpenPositions:
                    checks.append(
                        self._fail_check(
                            "account_policy_max_open_positions",
                            "Maximum open positions",
                            "Submitting this order would exceed the account max-open-positions policy.",
                        )
                    )

        estimated_notional = self._estimated_notional(payload)
        if opening_order and estimated_notional is not None and policy.maxSinglePositionExposure is not None:
            limit = self._policy_exposure_limit(configuration, account, policy)
            if limit is not None and estimated_notional > limit:
                checks.append(
                    self._fail_check(
                        "account_policy_max_single_position_exposure",
                        "Maximum single-position exposure",
                        "Submitting this order would exceed the account single-position exposure cap.",
                    )
                )
        return checks

    def _confirmation_check(
        self,
        *,
        payload: TradeOrderPlaceRequest,
        configuration: BrokerAccountConfiguration | None,
        granted_roles: list[str],
        expected_order_hash: str,
        expected_confirmation_token: str | None,
    ) -> TradeRiskCheck | None:
        if configuration is None or not configuration.effectivePolicy.requireOrderConfirmation:
            if payload.orderHash and payload.orderHash != expected_order_hash:
                return self._fail_check(
                    "stale_order_hash",
                    "Order confirmation hash",
                    "Order confirmation hash does not match the current order payload.",
                )
            return None

        if payload.policyVersion != configuration.configurationVersion:
            return self._fail_check(
                "stale_policy_version",
                "Policy version",
                "The account policy changed after preview; re-preview before submitting.",
            )
        if payload.orderHash != expected_order_hash:
            return self._fail_check(
                "stale_order_hash",
                "Order confirmation hash",
                "Order confirmation hash does not match the current order payload.",
            )
        if payload.confirmationToken != expected_confirmation_token:
            return self._fail_check(
                "stale_confirmation_token",
                "Order confirmation token",
                "Order confirmation token is missing or stale; re-preview before submitting.",
            )
        missing_roles = [
            role
            for role in self._confirmation_release_required_roles
            if role not in set(granted_roles)
        ]
        if missing_roles:
            return self._fail_check(
                "trade_confirmation_release",
                "Trade confirmation release role",
                f"Missing required roles: {', '.join(missing_roles)}.",
            )
        return None

    def _policy_exposure_limit(
        self,
        configuration: BrokerAccountConfiguration,
        account,
        policy: BrokerTradingPolicy,
    ) -> float | None:
        limit = policy.maxSinglePositionExposure
        if limit is None:
            return None
        if limit.mode == "notional_base_ccy":
            return float(limit.value)
        allocatable_capital = (
            configuration.allocation.allocatableCapital
            if configuration.allocation.allocatableCapital is not None
            else (account.buyingPower or account.equity)
        )
        if allocatable_capital is None:
            return None
        return float(allocatable_capital) * float(limit.value) / 100.0

    def _has_existing_position(self, account_id: str, symbol: str) -> bool:
        try:
            positions = self._repo.list_positions(account_id).positions
        except (AttributeError, LookupError, NotImplementedError):
            return False
        normalized_symbol = str(symbol or "").strip().upper()
        return any(position.symbol == normalized_symbol for position in positions)

    def _alpaca_order_payload(self, payload: TradeOrderPlaceRequest) -> dict[str, Any]:
        order: dict[str, Any] = {
            "symbol": payload.symbol,
            "side": payload.side,
            "type": payload.orderType,
            "time_in_force": payload.timeInForce,
            "client_order_id": self._alpaca_client_order_id(payload),
            "extended_hours": payload.allowExtendedHours,
        }
        if payload.quantity is not None:
            order["qty"] = payload.quantity
        if payload.notional is not None:
            order["notional"] = payload.notional
        if payload.limitPrice is not None:
            order["limit_price"] = payload.limitPrice
        if payload.stopPrice is not None:
            order["stop_price"] = payload.stopPrice
        return order

    @staticmethod
    def _alpaca_client_order_id(payload: TradeOrderPlaceRequest) -> str:
        digest = stable_hash(
            {
                "accountId": payload.accountId,
                "idempotencyKey": payload.idempotencyKey,
                "clientRequestId": payload.clientRequestId,
            }
        )
        return f"aa-{digest[:32]}"

    @staticmethod
    def _provider_value(payload: Any, key: str) -> str | None:
        if payload is None:
            return None
        if isinstance(payload, dict):
            value = payload.get(key)
        else:
            value = getattr(payload, key, None)
        if value is None or value == "":
            return None
        return str(value)

    @staticmethod
    def _provider_order_status(value: str | None) -> str:
        normalized = str(value or "").strip().lower()
        return {
            "new": "accepted",
            "open": "accepted",
            "accepted": "accepted",
            "pending_new": "submitted",
            "pending": "submitted",
            "submitted": "submitted",
            "working": "accepted",
            "partially_filled": "partially_filled",
            "filled": "filled",
            "done_for_day": "accepted",
            "canceled": "cancelled",
            "cancelled": "cancelled",
            "cancel_pending": "cancel_pending",
            "rejected": "rejected",
            "expired": "expired",
        }.get(normalized, "unknown_reconcile_required")

    @staticmethod
    def _order_hash(payload: TradeOrderPreviewRequest) -> str:
        return stable_hash(
            {
                "accountId": payload.accountId,
                "environment": payload.environment,
                "symbol": payload.symbol,
                "side": payload.side,
                "orderType": payload.orderType,
                "timeInForce": payload.timeInForce,
                "assetClass": payload.assetClass,
                "providerInstrumentId": payload.providerInstrumentId,
                "instrumentName": payload.instrumentName,
                "outcomeSide": payload.outcomeSide,
                "quantity": payload.quantity,
                "notional": payload.notional,
                "limitPrice": payload.limitPrice,
                "stopPrice": payload.stopPrice,
                "allowExtendedHours": payload.allowExtendedHours,
                "source": payload.source,
            }
        )

    @staticmethod
    def _confirmation_token(preview_id: str, order_hash: str, policy_version: int | None) -> str:
        token = stable_hash(
            {
                "previewId": preview_id,
                "orderHash": order_hash,
                "policyVersion": policy_version,
            }
        )
        return f"confirm-{token}"

    def _audit(
        self,
        *,
        account_id: str,
        provider: str,
        environment: str,
        event_type: str,
        severity: str,
        actor: str | None,
        order_id: str | None,
        client_request_id: str | None,
        idempotency_key: str | None,
        preview_id: str | None = None,
        confirmation_token_id: str | None = None,
        granted_roles: list[str] | None = None,
        status_before: str | None,
        status_after: str | None,
        summary: str,
        details: dict[str, Any],
    ) -> None:
        self._repo.save_audit_event(
            TradeDeskAuditEvent(
                eventId=new_trade_id("audit"),
                accountId=account_id,
                provider=provider,
                environment=environment,
                eventType=event_type,
                severity=severity,
                occurredAt=utc_now(),
                actor=actor,
                orderId=order_id,
                clientRequestId=client_request_id,
                idempotencyKey=idempotency_key,
                previewId=preview_id,
                confirmationTokenId=confirmation_token_id,
                statusBefore=status_before,
                statusAfter=status_after,
                summary=summary,
                grantedRoles=granted_roles or [],
                details=details,
            )
        )

    @staticmethod
    def _validate_path_account(path_value: str, payload_value: str) -> None:
        if str(path_value).strip() != str(payload_value).strip():
            raise TradeDeskError(400, "Path identifier does not match request payload.")

    @staticmethod
    def _estimated_notional(payload: TradeOrderPreviewRequest) -> float | None:
        if payload.notional is not None:
            return float(payload.notional)
        if payload.quantity is not None and payload.limitPrice is not None:
            return float(payload.quantity) * float(payload.limitPrice)
        return None

    @staticmethod
    def _fail_check(code: str, label: str, message: str) -> TradeRiskCheck:
        return TradeRiskCheck(
            checkId=code,
            code=code,
            label=label,
            status="fail",
            severity="critical",
            blocking=True,
            message=message,
        )

    @staticmethod
    def _blocking_message(checks: list[TradeRiskCheck]) -> str | None:
        for check in checks:
            if check.blocking and check.message:
                return check.message
        return None
