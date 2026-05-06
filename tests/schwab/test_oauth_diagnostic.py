import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from scripts.ops import schwab_oauth_diagnostic as diagnostic

FAKE_AUTH_MODULE_PATH = Path("C:/site-packages/schwab/auth.py")


class FakeSchwabPyAuthModule:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def get_auth_context(self, api_key: str, callback_url: str):
        self.calls.append((api_key, callback_url))
        return SimpleNamespace(
            authorization_url=(
                "https://api.schwabapi.com/v1/oauth/authorize"
                "?response_type=code&client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1&state=state-1"
            ),
            state="state-1",
        )


def _install_fake_schwab_py(monkeypatch: pytest.MonkeyPatch) -> FakeSchwabPyAuthModule:
    fake_auth = FakeSchwabPyAuthModule()
    monkeypatch.setattr(
        diagnostic,
        "_load_schwab_py_auth_module",
        lambda: (fake_auth, "1.5.1", FAKE_AUTH_MODULE_PATH),
    )
    return fake_auth


def test_load_env_later_file_overrides_earlier_file(monkeypatch, tmp_path):
    monkeypatch.delenv("SCHWAB_CLIENT_ID", raising=False)
    monkeypatch.delenv("SCHWAB_APP_CALLBACK_URL", raising=False)

    env_path = tmp_path / ".env"
    env_web_path = tmp_path / ".env.web"
    env_path.write_text(
        "\n".join(
            [
                "SCHWAB_CLIENT_ID=client-id",
                "SCHWAB_APP_CALLBACK_URL=https://deployed.example.com/callback",
            ]
        ),
        encoding="utf-8",
    )
    env_web_path.write_text("SCHWAB_APP_CALLBACK_URL=https://127.0.0.1", encoding="utf-8")

    diagnostic.load_env([env_path, env_web_path])

    assert os.environ["SCHWAB_CLIENT_ID"] == "client-id"
    assert os.environ["SCHWAB_APP_CALLBACK_URL"] == "https://127.0.0.1"


def test_build_authorization_diagnostic_uses_schwab_py_auth_context(monkeypatch: pytest.MonkeyPatch):
    fake_auth = _install_fake_schwab_py(monkeypatch)

    result = diagnostic.build_authorization_diagnostic(
        {
            "SCHWAB_CLIENT_ID": "client-id",
            "SCHWAB_APP_CALLBACK_URL": "https://127.0.0.1",
        }
    )

    assert fake_auth.calls == [("client-id", "https://127.0.0.1")]
    assert result.authorization_url == (
        "https://api.schwabapi.com/v1/oauth/authorize"
        "?response_type=code&client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1&state=state-1"
    )
    assert result.state == "state-1"
    assert result.package_name == "schwab-py"
    assert result.package_version == "1.5.1"
    assert result.auth_module_path == FAKE_AUTH_MODULE_PATH
    assert result.reference_url == "https://schwab-py.readthedocs.io/en/latest/auth.html"


def test_build_authorization_url_returns_schwab_py_url(monkeypatch: pytest.MonkeyPatch):
    _install_fake_schwab_py(monkeypatch)

    url = diagnostic.build_authorization_url(
        {
            "SCHWAB_CLIENT_ID": "client-id",
            "SCHWAB_APP_CALLBACK_URL": "https://127.0.0.1",
        }
    )

    assert url == (
        "https://api.schwabapi.com/v1/oauth/authorize"
        "?response_type=code&client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1&state=state-1"
    )


def test_build_authorization_url_requires_minimum_env():
    with pytest.raises(ValueError, match="SCHWAB_CLIENT_ID and SCHWAB_APP_CALLBACK_URL are required"):
        diagnostic.build_authorization_url({})


def test_installed_schwab_py_generates_reference_authorize_url():
    try:
        result = diagnostic.build_authorization_diagnostic(
            {
                "SCHWAB_CLIENT_ID": "client-id",
                "SCHWAB_APP_CALLBACK_URL": "https://127.0.0.1",
            }
        )
    except RuntimeError as exc:
        pytest.skip(str(exc))

    parsed = urlparse(result.authorization_url)
    query = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == diagnostic.SCHWAB_AUTHORIZE_URL
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["client-id"]
    assert query["redirect_uri"] == ["https://127.0.0.1"]
    assert query["state"] == [result.state]
    assert result.package_name == "schwab-py"
    assert result.reference_url == "https://schwab-py.readthedocs.io/en/latest/auth.html"
    assert result.auth_module_path.name == "auth.py"


def test_run_prints_package_provenance_request_and_response(monkeypatch: pytest.MonkeyPatch, capsys):
    _install_fake_schwab_py(monkeypatch)
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(
            401,
            headers={"content-type": "application/json"},
            json={"error": "invalid_client"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        diagnostic.run(
            http_client=client,
            env={
                "SCHWAB_CLIENT_ID": "client-id",
                "SCHWAB_APP_CALLBACK_URL": "https://127.0.0.1",
            },
        )

    output = capsys.readouterr().out
    assert requested_urls == [
        "https://api.schwabapi.com/v1/oauth/authorize"
        "?response_type=code&client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1&state=state-1"
    ]
    assert "----- SCHWAB-PY AUTH REFERENCE -----" in output
    assert "reference_url: https://schwab-py.readthedocs.io/en/latest/auth.html" in output
    assert "package: schwab-py==1.5.1" in output
    assert f"auth_module: {FAKE_AUTH_MODULE_PATH}" in output
    assert (
        "authorization_url: https://api.schwabapi.com/v1/oauth/authorize"
        "?response_type=code&client_id=client-id&redirect_uri=https%3A%2F%2F127.0.0.1&state=state-1"
    ) in output
    assert output.count("----- REQUEST -----") == 1
    assert output.count("----- RESPONSE -----") == 1
    assert output.index("----- REQUEST -----") < output.index("----- RESPONSE -----")
    assert "HTTP/1.1 401 Unauthorized" in output
    assert '{"error":"invalid_client"}' in output
