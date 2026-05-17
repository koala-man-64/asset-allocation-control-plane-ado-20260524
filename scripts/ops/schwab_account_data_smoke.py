"""Read-only Schwab account-data smoke diagnostic.

The script verifies the Schwab account-data path without exercising preview,
place, replace, or cancel order routes. It prints only redacted account labels
and payload counts so it can be attached to operational evidence safely.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TextIO

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.service.schwab_gateway import SchwabGateway, SchwabGatewaySessionExpiredError
from api.service.settings import SchwabSettings
from schwab.pending_auth import PostgresSchwabPendingAuthorizationRepository, pending_auth_ttl_seconds_from_env

DEFAULT_OPERATOR_PROJECT = Path.home() / "Projects" / "asset-allocation-control-plane"
DEFAULT_ENV_PATHS = (
    ROOT / ".env",
    ROOT / ".env.web",
    DEFAULT_OPERATOR_PROJECT / ".env",
    DEFAULT_OPERATOR_PROJECT / ".env.web",
)
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_RECONNECT_REQUIRED = 2


class SchwabReadGateway(Protocol):
    def get_session_state(self) -> dict[str, Any]: ...

    def get_account_numbers(self, *, subject: str | None) -> Any: ...

    def get_accounts(self, *, subject: str | None, fields: str | None = None) -> Any: ...

    def get_balance(self, *, account_number: str, subject: str | None) -> Any: ...

    def get_positions(self, *, account_number: str, subject: str | None) -> Any: ...

    def list_orders(
        self,
        *,
        subject: str | None,
        account_number: str | None = None,
        max_results: int | None = None,
        from_entered_time: str | None = None,
        to_entered_time: str | None = None,
        status: str | None = None,
    ) -> Any: ...

    def list_transactions(
        self,
        *,
        account_number: str,
        subject: str | None,
        start_date: str | None = None,
        end_date: str | None = None,
        types: str | None = None,
        symbol: str | None = None,
    ) -> Any: ...

    def get_user_preference(self, *, subject: str | None) -> Any: ...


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


def load_env(paths: Sequence[Path]) -> list[Path]:
    loaded = _existing_unique_paths(paths)
    for path in loaded:
        values = dotenv_values(path)
        for key, value in values.items():
            os.environ[str(key)] = "" if value is None else str(value)
    return loaded


def _mask_account(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "<missing>"
    return f"***{text[-4:]}" if len(text) > 4 else f"***{text}"


def _short_hash(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return text if len(text) <= 14 else f"{text[:6]}...{text[-6:]}"


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_sequence(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Mapping):
        for key in ("accounts", "orders", "transactions"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
        return [value]
    return []


def _payload_count(payload: Any) -> int:
    return len(_as_sequence(payload))


def _account_candidates(account_numbers_payload: Any, *, limit: int) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    for item in _as_sequence(account_numbers_payload):
        mapping = _as_mapping(item)
        account_number = str(mapping.get("accountNumber") or mapping.get("account_number") or "").strip()
        hash_value = str(mapping.get("hashValue") or mapping.get("hash_value") or "").strip()
        identifier = hash_value or account_number
        if not identifier:
            continue
        label = _mask_account(account_number) if account_number else _short_hash(identifier)
        candidates.append((identifier, label))
        if len(candidates) >= limit:
            break
    return candidates


def _print_session(session: Mapping[str, Any], *, output: TextIO) -> None:
    safe_keys = (
        "configured",
        "connected",
        "pending_connect",
        "pending_connect_expires_at",
        "has_access_token",
        "has_refresh_token",
        "token_expires_at",
        "connected_at",
        "refreshed_at",
    )
    print("Schwab session:", file=output)
    for key in safe_keys:
        if key in session:
            print(f"  {key}: {session[key]}", file=output)


def _print_payload_summary(label: str, payload: Any, *, output: TextIO) -> None:
    print(f"  {label}: returned count={_payload_count(payload)}", file=output)


def build_gateway(*, create_pending_auth: bool = False) -> SchwabGateway:
    dsn = str(os.environ.get("POSTGRES_DSN") or "").strip()
    pending_authorizations = None
    if create_pending_auth and dsn:
        pending_authorizations = PostgresSchwabPendingAuthorizationRepository(dsn)
    return SchwabGateway(
        SchwabSettings.from_env(),
        pending_authorizations=pending_authorizations,
        pending_auth_ttl_seconds=pending_auth_ttl_seconds_from_env(),
    )


def run_account_data_smoke(
    gateway: SchwabReadGateway,
    *,
    subject: str,
    account_limit: int,
    history_days: int,
    order_status: str,
    output: TextIO = sys.stdout,
) -> int:
    session = gateway.get_session_state()
    _print_session(session, output=output)
    if not session.get("configured"):
        print("failed: Schwab client credentials are not configured.", file=output)
        return EXIT_FAILED
    if not session.get("connected"):
        print("reconnect_required: no active Schwab token-store session was found.", file=output)
        return EXIT_RECONNECT_REQUIRED

    end = datetime.now(UTC).replace(microsecond=0)
    start = end - timedelta(days=max(1, history_days))
    start_text = start.isoformat().replace("+00:00", "Z")
    end_text = end.isoformat().replace("+00:00", "Z")

    account_numbers = gateway.get_account_numbers(subject=subject)
    _print_payload_summary("account_numbers", account_numbers, output=output)

    accounts = gateway.get_accounts(subject=subject, fields="positions")
    _print_payload_summary("accounts_with_positions", accounts, output=output)

    for account_number, label in _account_candidates(account_numbers, limit=account_limit):
        print(f"Account {label}:", file=output)
        _print_payload_summary(
            "balance",
            gateway.get_balance(account_number=account_number, subject=subject),
            output=output,
        )
        _print_payload_summary(
            "positions",
            gateway.get_positions(account_number=account_number, subject=subject),
            output=output,
        )
        _print_payload_summary(
            "orders",
            gateway.list_orders(
                subject=subject,
                account_number=account_number,
                max_results=10,
                from_entered_time=start_text,
                to_entered_time=end_text,
                status=order_status,
            ),
            output=output,
        )
        _print_payload_summary(
            "transactions",
            gateway.list_transactions(
                account_number=account_number,
                subject=subject,
                start_date=start_text,
                end_date=end_text,
            ),
            output=output,
        )

    _print_payload_summary("user_preference", gateway.get_user_preference(subject=subject), output=output)
    print("No Schwab preview, place, replace, or cancel calls were executed.", file=output)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run read-only Schwab account-data diagnostics without trading writes.",
    )
    parser.add_argument(
        "--env-file",
        action="append",
        default=None,
        help="Env file to load. Repeat to load multiple files. Defaults to repo/operator .env and .env.web.",
    )
    parser.add_argument("--subject", default="schwab-account-data-smoke")
    parser.add_argument("--account-limit", type=int, default=1)
    parser.add_argument("--history-days", type=int, default=7)
    parser.add_argument("--order-status", default="WORKING")
    parser.add_argument(
        "--create-pending-auth",
        action="store_true",
        help="Allow reconnect-required failures to create/reuse a pending Postgres auth request.",
    )
    parser.add_argument(
        "--allow-reconnect-required",
        action="store_true",
        help="Exit 0 when the only failure is missing/expired Schwab OAuth tokens.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    env_paths = tuple(Path(path) for path in args.env_file) if args.env_file is not None else DEFAULT_ENV_PATHS
    loaded = load_env(env_paths)
    if not loaded:
        print("No env files were found. Pass --env-file explicitly.", file=sys.stderr)
        return EXIT_FAILED

    print("Loaded env files:")
    for path in loaded:
        print(f"  {path}")
    print("This script performs Schwab account-data read calls only; it never calls trading write routes.")

    try:
        result = run_account_data_smoke(
            build_gateway(create_pending_auth=args.create_pending_auth),
            subject=args.subject,
            account_limit=max(1, args.account_limit),
            history_days=max(1, args.history_days),
            order_status=args.order_status,
        )
    except SchwabGatewaySessionExpiredError as exc:
        print(f"reconnect_required: {exc}", file=sys.stderr)
        result = EXIT_RECONNECT_REQUIRED
    except Exception as exc:
        print(f"failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED

    if result == EXIT_RECONNECT_REQUIRED and args.allow_reconnect_required:
        return EXIT_OK
    return result


if __name__ == "__main__":
    raise SystemExit(main())
