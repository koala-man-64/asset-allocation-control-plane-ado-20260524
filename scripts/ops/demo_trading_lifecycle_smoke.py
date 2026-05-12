"""Demo broker open-monitor-close lifecycle smoke.

This operator-facing script performs real demo/paper trading actions only after
an explicit acknowledgement flag. It refuses live environments, masks account
identifiers, and prints JSON-line evidence that can be summarized into Azure
Boards without exposing credentials.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alpaca.errors import AlpacaError, AlpacaNotConfiguredError
from api.service.alpaca_gateway import AlpacaGateway
from api.service.kalshi_gateway import KalshiGateway
from api.service.settings import AlpacaSettings, KalshiSettings
from kalshi import KalshiError, KalshiNotConfiguredError, normalize_private_key_pem


DEFAULT_OPERATOR_PROJECT = Path.home() / "Projects" / "asset-allocation-control-plane"
DEFAULT_ENV_PATHS = (
    ROOT / ".env",
    ROOT / ".env.web",
    DEFAULT_OPERATOR_PROJECT / ".env",
    DEFAULT_OPERATOR_PROJECT / ".env.web",
)
DEFAULT_ALPACA_SYMBOL = "SPY"
DEFAULT_ALPACA_NOTIONAL = Decimal("1.00")
DEFAULT_KALSHI_MAX_PRICE = Decimal("0.10")
SUBJECT = "demo-trading-lifecycle-smoke"

Provider = Literal["alpaca", "kalshi"]


class SmokeError(RuntimeError):
    """Operator-facing failure with a concise, non-secret message."""


def _existing_unique_paths(paths: Iterable[Path]) -> list[Path]:
    seen: set[Path] = set()
    result: list[Path] = []
    for path in paths:
        resolved = path.expanduser().resolve()
        if resolved in seen or not resolved.exists():
            continue
        seen.add(resolved)
        result.append(resolved)
    return result


def _load_env(paths: Sequence[Path]) -> list[Path]:
    loaded = _existing_unique_paths(paths)
    merged = dict(os.environ)
    for path in loaded:
        values = dotenv_values(path)
        for key, value in values.items():
            merged[str(key)] = "" if value is None else str(value)
    os.environ.update(merged)
    return loaded


def _selected_env_paths(env_files: Sequence[str] | None) -> list[Path]:
    if env_files is None:
        return list(DEFAULT_ENV_PATHS)
    return [Path(path) for path in env_files]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _emit(event: str, **fields: Any) -> None:
    payload = {"ts": _now_iso(), "event": event}
    payload.update(fields)
    print(json.dumps(payload, sort_keys=True, default=str))


def _mask_account(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= 4:
        return f"***{text}"
    return f"***{text[-4:]}"


def _decimal_or_zero(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _fmt_decimal(value: Any, places: str = "0.0001") -> str:
    return format(_decimal_or_zero(value).quantize(Decimal(places)), "f")


def _model_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "to_api_dict"):
        data = value.to_api_dict()
        return data if isinstance(data, dict) else {}
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return dict(value)
    return dict(getattr(value, "__dict__", {}) or {})


def _sleep_interval(seconds: int) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _assert_demo_trade_acknowledged(args: argparse.Namespace) -> None:
    if not args.acknowledge_demo_trade:
        raise SmokeError("Refusing to trade without --acknowledge-demo-trade.")


def _validate_provider_environment(provider: Provider, environment: str) -> None:
    if provider == "alpaca" and environment != "paper":
        raise SmokeError("Alpaca lifecycle smoke supports only --environment paper.")
    if provider == "kalshi" and environment != "demo":
        raise SmokeError("Kalshi lifecycle smoke supports only --environment demo.")


def _summarize_exception(exc: Exception) -> str:
    message = str(exc).strip() or type(exc).__name__
    if len(message) > 240:
        message = f"{message[:237]}..."
    return f"{type(exc).__name__}: {message}"


def _find_alpaca_position(positions: Sequence[Any], symbol: str) -> Any | None:
    normalized = symbol.upper()
    return next((item for item in positions if str(getattr(item, "symbol", "")).upper() == normalized), None)


def _wait_alpaca_fill(
    gateway: AlpacaGateway,
    *,
    environment: str,
    order_id: str,
    timeout_seconds: int,
) -> Any:
    deadline = time.monotonic() + timeout_seconds
    terminal_without_fill = {"canceled", "expired", "rejected", "failed"}
    last_order = None
    while time.monotonic() < deadline:
        order = gateway.get_order(environment=environment, order_id=order_id, subject=SUBJECT)
        last_order = order
        if str(order.status).lower() == "filled" and float(order.filled_qty or 0.0) > 0:
            return order
        if str(order.status).lower() in terminal_without_fill:
            raise SmokeError(f"Alpaca order {order_id} reached terminal status {order.status!r}.")
        _sleep_interval(5)
    status = getattr(last_order, "status", "unknown")
    raise SmokeError(f"Alpaca order {order_id} did not fill within {timeout_seconds} seconds; last status={status}.")


def _run_alpaca(args: argparse.Namespace) -> None:
    settings = AlpacaSettings.from_env()
    if not settings.paper_configured:
        raise SmokeError("Alpaca paper credentials are not configured.")

    symbol = str(args.symbol).strip().upper()
    notional = Decimal(str(args.alpaca_notional))
    client_order_id = f"demo-lifecycle-alpaca-{uuid.uuid4()}"
    gateway = AlpacaGateway(settings)
    open_order_id: str | None = None
    close_attempted = False
    filled_qty = Decimal("0")

    try:
        account = gateway.get_account(environment="paper", subject=SUBJECT)
        positions = gateway.list_positions(environment="paper", subject=SUBJECT)
        open_orders = gateway.list_orders(environment="paper", subject=SUBJECT, status="open", symbols=[symbol])
        existing_position = _find_alpaca_position(positions, symbol)
        if existing_position is not None and abs(float(existing_position.qty or 0.0)) > 0:
            raise SmokeError(f"Refusing to trade over existing Alpaca paper position in {symbol}.")
        if open_orders:
            raise SmokeError(f"Refusing to trade while Alpaca paper has open {symbol} orders.")

        _emit(
            "alpaca_precheck",
            environment="paper",
            account=_mask_account(account.account_number),
            status=account.status,
            symbol=symbol,
            open_orders=len(open_orders),
        )

        order = gateway.submit_order(
            environment="paper",
            subject=SUBJECT,
            order={
                "symbol": symbol,
                "side": "buy",
                "notional": float(notional),
                "type": "market",
                "time_in_force": "day",
                "client_order_id": client_order_id,
            },
        )
        open_order_id = order.id
        _emit("alpaca_open_submitted", environment="paper", symbol=symbol, order_id=open_order_id)

        filled_order = _wait_alpaca_fill(
            gateway,
            environment="paper",
            order_id=open_order_id,
            timeout_seconds=args.fill_timeout_seconds,
        )
        filled_qty = _decimal_or_zero(filled_order.filled_qty)
        _emit(
            "alpaca_open_filled",
            environment="paper",
            symbol=symbol,
            order_id=filled_order.id,
            filled_qty=_fmt_decimal(filled_qty),
        )

        _monitor_alpaca(gateway, symbol=symbol, monitor_seconds=args.monitor_seconds, interval=args.sample_interval_seconds)
    finally:
        if open_order_id and filled_qty <= 0:
            try:
                gateway.cancel_order(environment="paper", order_id=open_order_id, subject=SUBJECT)
                _emit("alpaca_open_cancelled", environment="paper", order_id=open_order_id)
            except Exception as exc:
                _emit("alpaca_open_cancel_failed", environment="paper", order_id=open_order_id, error=_summarize_exception(exc))
        if filled_qty > 0:
            close_attempted = True
            _close_alpaca_position(gateway, symbol=symbol, qty=filled_qty, timeout_seconds=args.fill_timeout_seconds)
        gateway.close()

    if close_attempted:
        _emit("alpaca_lifecycle_complete", environment="paper", symbol=symbol)


def _monitor_alpaca(gateway: AlpacaGateway, *, symbol: str, monitor_seconds: int, interval: int) -> None:
    end_at = time.monotonic() + monitor_seconds
    sample = 0
    while True:
        sample += 1
        account = gateway.get_account(environment="paper", subject=SUBJECT)
        positions = gateway.list_positions(environment="paper", subject=SUBJECT)
        orders = gateway.list_orders(environment="paper", subject=SUBJECT, status="all", symbols=[symbol])
        activities = gateway.list_activities(environment="paper", subject=SUBJECT, page_size=100)
        position = _find_alpaca_position(positions, symbol)
        _emit(
            "alpaca_sample",
            sample=sample,
            environment="paper",
            account=_mask_account(account.account_number),
            symbol=symbol,
            position_qty=_fmt_decimal(getattr(position, "qty", 0)),
            current_price=_fmt_decimal(getattr(position, "current_price", 0)),
            market_value=_fmt_decimal(getattr(position, "market_value", 0)),
            unrealized_pl=_fmt_decimal(getattr(position, "unrealized_pl", 0)),
            orders=len(orders),
            activities=len(activities),
        )
        if time.monotonic() >= end_at:
            break
        _sleep_interval(min(interval, max(0, int(end_at - time.monotonic()))))


def _close_alpaca_position(
    gateway: AlpacaGateway,
    *,
    symbol: str,
    qty: Decimal,
    timeout_seconds: int,
) -> None:
    close_order = gateway.submit_order(
        environment="paper",
        subject=SUBJECT,
        order={
            "symbol": symbol,
            "side": "sell",
            "qty": float(qty),
            "type": "market",
            "time_in_force": "day",
            "client_order_id": f"demo-lifecycle-alpaca-close-{uuid.uuid4()}",
        },
    )
    _emit("alpaca_close_submitted", environment="paper", symbol=symbol, order_id=close_order.id)
    filled = _wait_alpaca_fill(gateway, environment="paper", order_id=close_order.id, timeout_seconds=timeout_seconds)
    positions = gateway.list_positions(environment="paper", subject=SUBJECT)
    remaining = _find_alpaca_position(positions, symbol)
    remaining_qty = _decimal_or_zero(getattr(remaining, "qty", 0))
    if abs(remaining_qty) > Decimal("0.000001"):
        raise SmokeError(f"Alpaca close filled but remaining {symbol} qty is {remaining_qty}.")
    open_orders = gateway.list_orders(environment="paper", subject=SUBJECT, status="open", symbols=[symbol])
    if open_orders:
        raise SmokeError(f"Alpaca close filled but {len(open_orders)} related open orders remain.")
    _emit("alpaca_close_filled", environment="paper", symbol=symbol, order_id=filled.id, filled_qty=_fmt_decimal(filled.filled_qty))


def _prompt_kalshi_demo_credentials_if_needed(*, non_interactive: bool) -> None:
    api_key = str(os.environ.get("KALSHI_DEMO_API_KEY_ID") or "").strip()
    private_key = normalize_private_key_pem(os.environ.get("KALSHI_DEMO_PRIVATE_KEY_PEM"))
    if api_key and private_key:
        return
    if non_interactive:
        raise SmokeError("Kalshi demo credentials are missing and --non-interactive was set.")

    if not api_key:
        api_key = getpass.getpass("KALSHI_DEMO_API_KEY_ID: ").strip()
        if not api_key:
            raise SmokeError("No Kalshi demo API key id was provided.")
        os.environ["KALSHI_DEMO_API_KEY_ID"] = api_key

    if not private_key:
        raw = getpass.getpass("KALSHI_DEMO_PRIVATE_KEY_PEM or PEM file path: ").strip()
        if not raw:
            raise SmokeError("No Kalshi demo private key was provided.")
        key_path = Path(raw).expanduser()
        if key_path.exists():
            private_key = key_path.read_text(encoding="utf-8")
        else:
            private_key = normalize_private_key_pem(raw)
        if not private_key:
            raise SmokeError("Kalshi demo private key was blank after normalization.")
        os.environ["KALSHI_DEMO_PRIVATE_KEY_PEM"] = private_key


def _market_close_is_safe(close_time: Any) -> bool:
    if close_time is None:
        return False
    if isinstance(close_time, datetime):
        value = close_time
    else:
        value = datetime.fromisoformat(str(close_time).replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc) > datetime.now(timezone.utc) + timedelta(minutes=15)


def _select_kalshi_market(
    gateway: KalshiGateway,
    *,
    max_price: Decimal,
    depth: int,
    outcome_side: str,
) -> tuple[Any, str, Decimal]:
    markets_page = gateway.list_markets(environment="demo", subject=SUBJECT, limit=100, status="open")
    best: tuple[Decimal, Any, str, Any] | None = None
    for market in getattr(markets_page, "markets", []):
        if not _market_close_is_safe(getattr(market, "close_time", None)):
            continue
        orderbook = gateway.get_orderbook(environment="demo", ticker=market.ticker, depth=depth, subject=SUBJECT)
        if not getattr(orderbook, "yes_dollars", None) and not getattr(orderbook, "no_dollars", None):
            continue

        candidates: list[tuple[str, Decimal]] = []
        yes_ask = _decimal_or_zero(getattr(market, "yes_ask_dollars", None))
        no_ask = _decimal_or_zero(getattr(market, "no_ask_dollars", None))
        yes_size = _decimal_or_zero(getattr(market, "yes_ask_size_fp", None))
        if outcome_side in {"auto", "yes"} and Decimal("0") < yes_ask <= max_price and yes_size > 0:
            candidates.append(("yes", yes_ask))
        if outcome_side in {"auto", "no"} and Decimal("0") < no_ask <= max_price:
            candidates.append(("no", no_ask))
        if candidates:
            side, price = min(candidates, key=lambda item: item[1])
            if best is None or price < best[0]:
                best = (price, market, side, orderbook)

    if best is not None:
        price, market, side, orderbook = best
        _emit(
            "kalshi_market_selected",
            environment="demo",
            ticker=market.ticker,
            side=side,
            ask_price=_fmt_decimal(price),
            close_time=str(market.close_time),
            yes_levels=len(getattr(orderbook, "yes_dollars", [])),
            no_levels=len(getattr(orderbook, "no_dollars", [])),
        )
        return market, side, price

    raise SmokeError(f"No open Kalshi demo market had a yes/no ask at or below ${max_price}.")


def _kalshi_price_field(side: str) -> str:
    return "yes_price_dollars" if side == "yes" else "no_price_dollars"


def _kalshi_event_open_side_and_price(outcome_side: str, outcome_price: Decimal) -> tuple[str, Decimal]:
    if outcome_side == "yes":
        return "bid", outcome_price
    return "ask", Decimal("1.0000") - outcome_price


def _kalshi_event_close_side_and_price(outcome_side: str, market: Any) -> tuple[str, Decimal]:
    if outcome_side == "yes":
        bid_price = _decimal_or_zero(getattr(market, "yes_bid_dollars", None))
        if bid_price <= 0:
            raise SmokeError(f"Cannot close Kalshi {market.ticker} yes exposure because no yes bid is available.")
        return "ask", bid_price

    no_bid = _decimal_or_zero(getattr(market, "no_bid_dollars", None))
    if no_bid <= 0:
        raise SmokeError(f"Cannot close Kalshi {market.ticker} no exposure because no no bid is available.")
    return "bid", Decimal("1.0000") - no_bid


def _kalshi_filled_count(order: Any) -> Decimal:
    return _decimal_or_zero(getattr(order, "fill_count_fp", None))


def _wait_kalshi_fill(
    gateway: KalshiGateway,
    *,
    order_id: str,
    min_count: Decimal,
    timeout_seconds: int,
) -> Any:
    deadline = time.monotonic() + timeout_seconds
    terminal_without_fill = {"canceled", "cancelled", "rejected"}
    last_order = None
    while time.monotonic() < deadline:
        order = gateway.get_order(environment="demo", order_id=order_id, subject=SUBJECT)
        last_order = order
        if _kalshi_filled_count(order) >= min_count:
            return order
        if str(getattr(order, "status", "")).lower() in terminal_without_fill:
            raise SmokeError(f"Kalshi order {order_id} reached terminal status {order.status!r}.")
        _sleep_interval(5)
    status = getattr(last_order, "status", "unknown")
    raise SmokeError(f"Kalshi order {order_id} did not fill within {timeout_seconds} seconds; last status={status}.")


def _run_kalshi(args: argparse.Namespace) -> None:
    _prompt_kalshi_demo_credentials_if_needed(non_interactive=args.non_interactive)
    settings = KalshiSettings.from_env()
    if not settings.demo_configured:
        raise SmokeError("Kalshi demo credentials are not configured.")

    gateway = KalshiGateway(settings)
    order_id: str | None = None
    opening_remaining_count = Decimal("0")
    close_attempted = False
    filled_count = Decimal("0")
    market = None
    side = ""

    try:
        balance = gateway.get_balance(environment="demo", subaccount=0, subject=SUBJECT)
        _emit(
            "kalshi_precheck",
            environment="demo",
            balance_updated_ts=getattr(balance, "updated_ts", None),
            portfolio_value_present=bool(getattr(balance, "portfolio_value", None) is not None),
        )
        market, side, price = _select_kalshi_market(
            gateway,
            max_price=Decimal(str(args.kalshi_max_price_dollars)),
            depth=args.kalshi_depth,
            outcome_side=str(args.kalshi_side),
        )
        event_side, event_price = _kalshi_event_open_side_and_price(side, price)
        order_payload = {
            "ticker": market.ticker,
            "side": event_side,
            "count": "1.00",
            "price": _fmt_decimal(event_price),
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "cancel_order_on_pause": True,
            "subaccount": 0,
            "client_order_id": f"demo-lifecycle-kalshi-{uuid.uuid4()}",
        }
        order = gateway.create_event_order(environment="demo", order=order_payload, subject=SUBJECT)
        order_id = order.order_id
        filled_count = _decimal_or_zero(order.fill_count)
        opening_remaining_count = _decimal_or_zero(order.remaining_count)
        _emit(
            "kalshi_open_submitted",
            environment="demo",
            ticker=market.ticker,
            side=side,
            event_book_side=event_side,
            order_id=order_id,
            fill_count=_fmt_decimal(filled_count, "0.01"),
            remaining_count=_fmt_decimal(opening_remaining_count, "0.01"),
        )

        if filled_count < Decimal("1"):
            raise SmokeError(
                f"Kalshi demo open order {order_id} did not fill immediately; "
                f"fill_count={filled_count} remaining_count={opening_remaining_count}."
            )

        _emit(
            "kalshi_open_filled",
            environment="demo",
            ticker=market.ticker,
            side=side,
            order_id=order.order_id,
            fill_count=_fmt_decimal(filled_count, "0.01"),
        )

        _monitor_kalshi(
            gateway,
            ticker=market.ticker,
            monitor_seconds=args.monitor_seconds,
            interval=args.sample_interval_seconds,
            depth=args.kalshi_depth,
        )
    finally:
        if order_id and filled_count <= 0 and opening_remaining_count > 0:
            try:
                gateway.cancel_event_order(environment="demo", order_id=order_id, subaccount=0, subject=SUBJECT)
                _emit("kalshi_open_cancelled", environment="demo", order_id=order_id)
            except Exception as exc:
                _emit("kalshi_open_cancel_failed", environment="demo", order_id=order_id, error=_summarize_exception(exc))
        if market is not None and filled_count > 0:
            close_attempted = True
            _close_kalshi_position(
                gateway,
                ticker=market.ticker,
                side=side,
                count_fp=filled_count,
                timeout_seconds=args.fill_timeout_seconds,
            )
        gateway.close()

    if close_attempted:
        _emit("kalshi_lifecycle_complete", environment="demo", ticker=market.ticker, side=side)


def _monitor_kalshi(
    gateway: KalshiGateway,
    *,
    ticker: str,
    monitor_seconds: int,
    interval: int,
    depth: int,
) -> None:
    end_at = time.monotonic() + monitor_seconds
    sample = 0
    while True:
        sample += 1
        balance = gateway.get_balance(environment="demo", subaccount=0, subject=SUBJECT)
        positions = gateway.list_positions(environment="demo", subject=SUBJECT, ticker=ticker, subaccount=0)
        orders = gateway.list_orders(environment="demo", subject=SUBJECT, ticker=ticker, limit=100, subaccount=0)
        market = gateway.get_market(environment="demo", ticker=ticker, subject=SUBJECT)
        orderbook = gateway.get_orderbook(environment="demo", ticker=ticker, depth=depth, subject=SUBJECT)
        queue_positions_count: int | None = None
        queue_positions_error: str | None = None
        try:
            queue_positions = gateway.get_queue_positions(environment="demo", subject=SUBJECT, market_tickers=ticker)
            queue_positions_count = len(getattr(queue_positions, "queue_positions", []))
        except KalshiError as exc:
            queue_positions_error = _summarize_exception(exc)
        position = next((item for item in getattr(positions, "market_positions", []) if item.ticker == ticker), None)
        fields = {
            "sample": sample,
            "environment": "demo",
            "ticker": ticker,
            "balance_updated_ts": getattr(balance, "updated_ts", None),
            "position_fp": _fmt_decimal(getattr(position, "position_fp", 0), "0.01"),
            "market_exposure_dollars": _fmt_decimal(getattr(position, "market_exposure_dollars", 0)),
            "resting_orders_count": getattr(position, "resting_orders_count", 0),
            "orders": len(getattr(orders, "orders", [])),
            "queue_positions": queue_positions_count,
            "yes_bid": _fmt_decimal(getattr(market, "yes_bid_dollars", 0)),
            "yes_ask": _fmt_decimal(getattr(market, "yes_ask_dollars", 0)),
            "no_bid": _fmt_decimal(getattr(market, "no_bid_dollars", 0)),
            "no_ask": _fmt_decimal(getattr(market, "no_ask_dollars", 0)),
            "yes_levels": len(getattr(orderbook, "yes_dollars", [])),
            "no_levels": len(getattr(orderbook, "no_dollars", [])),
        }
        if queue_positions_error:
            fields["queue_positions_error"] = queue_positions_error
        _emit("kalshi_sample", **fields)
        if time.monotonic() >= end_at:
            break
        _sleep_interval(min(interval, max(0, int(end_at - time.monotonic()))))


def _close_kalshi_position(
    gateway: KalshiGateway,
    *,
    ticker: str,
    side: str,
    count_fp: Decimal,
    timeout_seconds: int,
) -> None:
    market = gateway.get_market(environment="demo", ticker=ticker, subject=SUBJECT)
    event_side, event_price = _kalshi_event_close_side_and_price(side, market)

    payload = {
        "ticker": ticker,
        "side": event_side,
        "count": _fmt_decimal(count_fp, "0.01"),
        "price": _fmt_decimal(event_price),
        "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross",
        "reduce_only": True,
        "cancel_order_on_pause": True,
        "subaccount": 0,
        "client_order_id": f"demo-lifecycle-kalshi-close-{uuid.uuid4()}",
    }
    close_order = gateway.create_event_order(environment="demo", order=payload, subject=SUBJECT)
    close_fill_count = _decimal_or_zero(close_order.fill_count)
    close_remaining_count = _decimal_or_zero(close_order.remaining_count)
    _emit(
        "kalshi_close_submitted",
        environment="demo",
        ticker=ticker,
        side=side,
        event_book_side=event_side,
        order_id=close_order.order_id,
        fill_count=_fmt_decimal(close_fill_count, "0.01"),
        remaining_count=_fmt_decimal(close_remaining_count, "0.01"),
    )
    if close_fill_count < count_fp:
        if close_remaining_count > 0:
            try:
                gateway.cancel_event_order(environment="demo", order_id=close_order.order_id, subaccount=0, subject=SUBJECT)
                _emit("kalshi_close_cancelled", environment="demo", order_id=close_order.order_id)
            except Exception as exc:
                _emit("kalshi_close_cancel_failed", environment="demo", order_id=close_order.order_id, error=_summarize_exception(exc))
        raise SmokeError(
            f"Kalshi close order {close_order.order_id} did not fill completely; "
            f"fill_count={close_fill_count} remaining_count={close_remaining_count}."
        )

    positions = gateway.list_positions(environment="demo", subject=SUBJECT, ticker=ticker, subaccount=0)
    position = next((item for item in getattr(positions, "market_positions", []) if item.ticker == ticker), None)
    remaining = _decimal_or_zero(getattr(position, "position_fp", 0))
    if abs(remaining) > Decimal("0.01"):
        raise SmokeError(f"Kalshi close filled but remaining {ticker} position_fp is {remaining}.")
    open_orders = gateway.list_orders(environment="demo", subject=SUBJECT, ticker=ticker, status="resting", limit=100, subaccount=0)
    if getattr(open_orders, "orders", []):
        raise SmokeError(f"Kalshi close filled but {len(open_orders.orders)} related open orders remain.")
    _emit(
        "kalshi_close_filled",
        environment="demo",
        ticker=ticker,
        side=side,
        order_id=close_order.order_id,
        fill_count=_fmt_decimal(close_fill_count, "0.01"),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Open, monitor, and close a minimal Alpaca paper or Kalshi demo position.",
    )
    parser.add_argument("--provider", choices=("alpaca", "kalshi"), required=True)
    parser.add_argument("--environment", choices=("paper", "demo"), required=True)
    parser.add_argument(
        "--env-file",
        action="append",
        default=None,
        help="Env file to load. Repeat to load multiple files in order. Defaults to repo/operator .env and .env.web.",
    )
    parser.add_argument("--monitor-seconds", type=int, default=600)
    parser.add_argument("--sample-interval-seconds", type=int, default=30)
    parser.add_argument("--fill-timeout-seconds", type=int, default=120)
    parser.add_argument("--acknowledge-demo-trade", action="store_true")
    parser.add_argument("--non-interactive", action="store_true", help="Fail instead of prompting for missing credentials.")
    parser.add_argument("--symbol", default=DEFAULT_ALPACA_SYMBOL)
    parser.add_argument("--alpaca-notional", default=str(DEFAULT_ALPACA_NOTIONAL))
    parser.add_argument("--kalshi-max-price-dollars", default=str(DEFAULT_KALSHI_MAX_PRICE))
    parser.add_argument("--kalshi-side", choices=("auto", "yes", "no"), default="auto")
    parser.add_argument("--kalshi-depth", type=int, default=5)
    return parser


def run(args: argparse.Namespace) -> None:
    provider = str(args.provider).lower()
    environment = str(args.environment).lower()
    _validate_provider_environment(provider, environment)
    _assert_demo_trade_acknowledged(args)

    loaded_paths = _load_env(_selected_env_paths(args.env_file))
    _emit(
        "env_loaded",
        provider=provider,
        environment=environment,
        env_files=[str(path) for path in loaded_paths],
        monitor_seconds=args.monitor_seconds,
        sample_interval_seconds=args.sample_interval_seconds,
    )

    if provider == "alpaca":
        _run_alpaca(args)
    elif provider == "kalshi":
        _run_kalshi(args)
    else:
        raise SmokeError(f"Unsupported provider={provider!r}.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        run(args)
    except (SmokeError, AlpacaNotConfiguredError, AlpacaError, KalshiNotConfiguredError, KalshiError, ValueError) as exc:
        _emit("smoke_failed", error=_summarize_exception(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
