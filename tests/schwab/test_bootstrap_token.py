import base64
import os
from datetime import UTC, datetime

import httpx

from schwab import bootstrap_token as bootstrap_module
from schwab.bootstrap_token import bootstrap_tokens_from_callback, bootstrap_tokens_via_loopback, build_parser


def test_bootstrap_tokens_from_callback_keeps_tokens_out_of_env_file(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "SCHWAB_CLIENT_ID=client-id",
                "SCHWAB_CLIENT_SECRET=client-secret",
                "SCHWAB_APP_CALLBACK_URL=https://127.0.0.1",
            ]
        ),
        encoding="utf-8",
    )
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers["Authorization"]
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(
            200,
            json={
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "api",
                "refresh_token": "refresh-token-from-api",
                "access_token": "access-token-from-api",
                "id_token": "id-token-from-api",
            },
        )

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)

    result = bootstrap_tokens_from_callback(
        "https://127.0.0.1/?code=abc%40example.com&session=session-1",
        env_file=env_path,
        state="opaque-state",
        http_client=http_client,
    )

    expected_basic = base64.b64encode(b"client-id:client-secret").decode("ascii")
    assert result.authorization_url == (
        "https://api.schwabapi.com/v1/oauth/authorize"
        "?client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1"
    )
    assert captured["url"] == "https://api.schwabapi.com/v1/oauth/token"
    assert captured["authorization"] == f"Basic {expected_basic}"
    assert captured["body"] == "grant_type=authorization_code&code=abc%40example.com&redirect_uri=https%3A%2F%2F127.0.0.1"
    assert result.tokens.access_token == "access-token-from-api"
    assert result.tokens.refresh_token == "refresh-token-from-api"

    saved = env_path.read_text(encoding="utf-8")
    assert "SCHWAB_ACCESS_TOKEN" not in saved
    assert "SCHWAB_REFRESH_TOKEN" not in saved


class _FakeListener:
    def __init__(self) -> None:
        self.started = False
        self.closed = False
        self.timeout = None

    def start(self) -> None:
        self.started = True

    def wait_for_code(self, *, timeout: int) -> str:
        self.timeout = timeout
        assert self.started is True
        return "loopback-code"

    def close(self) -> None:
        self.closed = True


class _FakeStore:
    def __init__(self) -> None:
        self.saved = None

    def save(self, tokens, *, obtained_at, refresh_token_obtained_at, last_warning_sent_at=None) -> None:
        self.saved = {
            "tokens": tokens,
            "obtained_at": obtained_at,
            "refresh_token_obtained_at": refresh_token_obtained_at,
            "last_warning_sent_at": last_warning_sent_at,
        }


class _FakeNotifier:
    def __init__(self) -> None:
        self.links: list[str] = []

    def send_auth_link(self, authorize_url: str) -> None:
        self.links.append(authorize_url)


class _EnvBackedFakeStore(_FakeStore):
    def __init__(self) -> None:
        super().__init__()
        self.connection_string = os.environ.get("AZURE_STORAGE_CONNECTION_STRING")
        assert self.connection_string == "UseDevelopmentStorage=true"


class _EnvBackedFakeNotifier(_FakeNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.app_password = os.environ.get("GMAIL_APP_PASSWORD")
        assert self.app_password == "gmail-secret"


def test_parser_defaults_to_loopback_mode() -> None:
    args = build_parser().parse_args([])

    assert args.mode == "loopback"
    assert args.no_email is False


def test_bootstrap_tokens_via_loopback_saves_tokens_and_sends_email(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "SCHWAB_CLIENT_ID=client-id",
                "SCHWAB_CLIENT_SECRET=client-secret",
                "SCHWAB_APP_CALLBACK_URL=https://127.0.0.1:8182",
            ]
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.content.decode("utf-8") == (
            "grant_type=authorization_code&code=loopback-code&redirect_uri=https%3A%2F%2F127.0.0.1%3A8182"
        )
        return httpx.Response(
            200,
            json={
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "api",
                "refresh_token": "refresh-token-from-api",
                "access_token": "access-token-from-api",
                "id_token": "id-token-from-api",
            },
        )

    listener = _FakeListener()
    store = _FakeStore()
    notifier = _FakeNotifier()
    http_client = httpx.Client(transport=httpx.MockTransport(handler))

    result = bootstrap_tokens_via_loopback(
        env_file=env_path,
        listener_timeout=123,
        http_client=http_client,
        token_store=store,  # type: ignore[arg-type]
        listener_factory=lambda: listener,  # type: ignore[return-value]
        notifier=notifier,  # type: ignore[arg-type]
    )

    assert result.tokens.access_token == "access-token-from-api"
    assert listener.timeout == 123
    assert listener.closed is True
    assert notifier.links == [result.authorization_url]
    assert store.saved is not None
    assert store.saved["tokens"].refresh_token == "refresh-token-from-api"
    assert isinstance(store.saved["obtained_at"], datetime)
    assert store.saved["obtained_at"].tzinfo == UTC


def test_bootstrap_tokens_via_loopback_loads_env_for_store_and_notifier(monkeypatch, tmp_path):
    monkeypatch.delenv("AZURE_STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("GMAIL_APP_PASSWORD", raising=False)
    monkeypatch.setattr(bootstrap_module, "TokenStore", _EnvBackedFakeStore)
    monkeypatch.setattr(bootstrap_module, "EmailNotifier", _EnvBackedFakeNotifier)
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "SCHWAB_CLIENT_ID=client-id",
                "SCHWAB_CLIENT_SECRET=client-secret",
                "SCHWAB_APP_CALLBACK_URL=https://127.0.0.1:8182",
                "AZURE_STORAGE_CONNECTION_STRING=UseDevelopmentStorage=true",
                "GMAIL_APP_PASSWORD=gmail-secret",
            ]
        ),
        encoding="utf-8",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "api",
                "refresh_token": "refresh-token-from-api",
                "access_token": "access-token-from-api",
                "id_token": "id-token-from-api",
            },
        )

    result = bootstrap_tokens_via_loopback(
        env_file=env_path,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        listener_factory=_FakeListener,  # type: ignore[arg-type]
    )

    assert result.tokens.access_token == "access-token-from-api"
    assert os.environ["AZURE_STORAGE_CONNECTION_STRING"] == "UseDevelopmentStorage=true"
    assert os.environ["GMAIL_APP_PASSWORD"] == "gmail-secret"


def test_bootstrap_tokens_via_loopback_no_email_skips_notifier(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "\n".join(
            [
                "SCHWAB_CLIENT_ID=client-id",
                "SCHWAB_CLIENT_SECRET=client-secret",
                "SCHWAB_APP_CALLBACK_URL=https://127.0.0.1:8182",
            ]
        ),
        encoding="utf-8",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "expires_in": 1800,
                "token_type": "Bearer",
                "scope": "api",
                "refresh_token": "refresh-token-from-api",
                "access_token": "access-token-from-api",
                "id_token": "id-token-from-api",
            },
        )

    notifier = _FakeNotifier()
    bootstrap_tokens_via_loopback(
        env_file=env_path,
        emit_email=False,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        token_store=_FakeStore(),  # type: ignore[arg-type]
        listener_factory=_FakeListener,  # type: ignore[arg-type]
        notifier=notifier,  # type: ignore[arg-type]
    )

    assert notifier.links == []
