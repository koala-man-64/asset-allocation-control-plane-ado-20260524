"""Schwab OAuth bootstrap helpers for loopback and pasted callback flows."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

import httpx
from dotenv import load_dotenv

from schwab.client import SchwabClient, SchwabOAuthTokens
from schwab.local_env import load_schwab_config
from schwab.loopback_listener import LoopbackCallbackListener
from schwab.notify_email import EmailNotifier
from schwab.token_store import TokenStore


@dataclass(frozen=True)
class SchwabBootstrapResult:
    authorization_url: str
    tokens: SchwabOAuthTokens


def bootstrap_tokens_from_callback(
    callback_url: str,
    *,
    env_file: str | Path | None = None,
    state: str | None = None,
    http_client: httpx.Client | None = None,
) -> SchwabBootstrapResult:
    env_path, config = load_schwab_config(env_file)
    with SchwabClient(config, http_client=http_client) as client:
        authorization_url = client.build_authorization_url(state=state)
        authorization_code = client.extract_authorization_code(callback_url)
        tokens = client.exchange_authorization_code(authorization_code)

    return SchwabBootstrapResult(
        authorization_url=authorization_url,
        tokens=tokens,
    )


def bootstrap_tokens_via_loopback(
    *,
    env_file: str | Path | None = None,
    state: str | None = None,
    listener_timeout: int = 300,
    emit_email: bool = True,
    http_client: httpx.Client | None = None,
    token_store: TokenStore | None = None,
    listener_factory: Callable[[], LoopbackCallbackListener] | None = None,
    notifier: EmailNotifier | None = None,
) -> SchwabBootstrapResult:
    env_path, config = load_schwab_config(env_file)
    _load_runtime_env(env_path)
    store = token_store or TokenStore()
    listener = (listener_factory or LoopbackCallbackListener)()
    with SchwabClient(config, http_client=http_client) as client:
        authorization_url = client.build_authorization_url(state=state)
        try:
            listener.start()
            if emit_email:
                (notifier or EmailNotifier()).send_auth_link(authorization_url)
            authorization_code = listener.wait_for_code(timeout=listener_timeout)
        finally:
            listener.close()
        tokens = client.exchange_authorization_code(authorization_code)

    _save_tokens(store, tokens)
    return SchwabBootstrapResult(
        authorization_url=authorization_url,
        tokens=tokens,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bootstrap Schwab OAuth tokens using a local loopback listener or pasted callback URL.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="Path to the local env file to read and update. Defaults to .env in the current working directory.",
    )
    parser.add_argument(
        "--state",
        default=None,
        help="Accepted for compatibility; Schwab's authorize URL template does not include state.",
    )
    parser.add_argument(
        "--callback-url",
        default=None,
        help="Full redirected callback URL for --mode paste. If omitted in paste mode, the script prompts for it.",
    )
    parser.add_argument(
        "--mode",
        choices=("loopback", "paste"),
        default="loopback",
        help="Bootstrap mode. loopback starts an HTTPS listener on 127.0.0.1:8182; paste prompts for the callback URL.",
    )
    parser.add_argument(
        "--listener-timeout",
        type=int,
        default=300,
        help="Seconds to wait for Schwab to call back to the local loopback listener.",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Do not send the authorization link by email. The link is still printed to stdout.",
    )
    return parser


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _load_runtime_env(env_path: Path) -> None:
    load_dotenv(env_path, override=True)


def _save_tokens(token_store: TokenStore, tokens: SchwabOAuthTokens) -> None:
    now = _utc_now()
    token_store.save(tokens, obtained_at=now, refresh_token_obtained_at=now)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        env_path, config = load_schwab_config(args.env_file)
        _load_runtime_env(env_path)
        with SchwabClient(config) as client:
            authorization_url = client.build_authorization_url(state=args.state)

        print("Open this Schwab authorization URL in your browser:")
        print(authorization_url)
        print()
        store = TokenStore()
        if args.mode == "loopback":
            print("Waiting for Schwab to redirect to https://127.0.0.1:8182. Your browser may show a certificate warning.")
            print()
            result = bootstrap_tokens_via_loopback(
                env_file=env_path,
                state=args.state,
                listener_timeout=args.listener_timeout,
                emit_email=not args.no_email,
                token_store=store,
            )
        else:
            print("After Schwab redirects to your loopback callback, copy the full URL from the browser address bar.")
            print()
            callback_url = args.callback_url or input("Paste the full redirected callback URL: ").strip()
            result = bootstrap_tokens_from_callback(
                callback_url,
                env_file=env_path,
                state=args.state,
            )
            _save_tokens(store, result.tokens)
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Schwab bootstrap failed: {exc}", file=sys.stderr)
        return 1

    print("Schwab OAuth code exchange succeeded. Tokens were written to the shared Schwab token store.")
    print(f"Access token lifetime: {result.tokens.expires_in} seconds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
