"""Schwab OAuth authorize request diagnostic backed by schwab-py."""

from __future__ import annotations

import importlib
import importlib.metadata as package_metadata
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_PATHS = (ROOT / ".env", ROOT / ".env.web")
SCHWAB_AUTHORIZE_URL = "https://api.schwabapi.com/v1/oauth/authorize"
SCHWAB_PY_DISTRIBUTION = "schwab-py"
SCHWAB_PY_AUTH_REFERENCE_URL = "https://schwab-py.readthedocs.io/en/latest/auth.html"


@dataclass(frozen=True)
class AuthorizationDiagnostic:
    authorization_url: str
    state: str
    package_name: str
    package_version: str
    auth_module_path: Path
    reference_url: str


def load_env(paths: Sequence[Path] = DEFAULT_ENV_PATHS) -> None:
    for path in paths:
        load_dotenv(path, override=True)


def _required_env(env: Mapping[str, str], key: str) -> str:
    value = str(env.get(key) or "").strip()
    if not value:
        raise ValueError("SCHWAB_CLIENT_ID and SCHWAB_APP_CALLBACK_URL are required.")
    return value


def _points_to_repo_root(path_entry: str) -> bool:
    try:
        return Path(path_entry or os.getcwd()).resolve() == ROOT
    except OSError:
        return False


def _clear_schwab_modules() -> dict[str, ModuleType]:
    previous = {
        name: module
        for name, module in sys.modules.items()
        if name == "schwab" or name.startswith("schwab.")
    }
    for name in previous:
        sys.modules.pop(name, None)
    return previous


def _restore_schwab_modules(previous: Mapping[str, ModuleType]) -> None:
    for name in [name for name in sys.modules if name == "schwab" or name.startswith("schwab.")]:
        sys.modules.pop(name, None)
    sys.modules.update(previous)


def _load_schwab_py_auth_module() -> tuple[ModuleType, str, Path]:
    try:
        distribution = package_metadata.distribution(SCHWAB_PY_DISTRIBUTION)
    except package_metadata.PackageNotFoundError as exc:
        raise RuntimeError(
            "schwab-py is required for this diagnostic. Install it with: "
            "python -m pip install schwab-py==1.5.1"
        ) from exc

    package_root = Path(distribution.locate_file("")).resolve()
    expected_auth_module = Path(distribution.locate_file("schwab/auth.py")).resolve()
    previous_path = list(sys.path)
    previous_schwab_modules = _clear_schwab_modules()

    try:
        sys.path = [
            str(package_root),
            *[entry for entry in previous_path if not _points_to_repo_root(entry)],
        ]
        auth_module = importlib.import_module("schwab.auth")
        loaded_path = Path(str(getattr(auth_module, "__file__", ""))).resolve()
        if loaded_path != expected_auth_module:
            raise RuntimeError(
                "Loaded schwab.auth from an unexpected location: "
                f"{loaded_path}. Expected schwab-py module at {expected_auth_module}."
            )
        return auth_module, distribution.version, loaded_path
    finally:
        _restore_schwab_modules(previous_schwab_modules)
        sys.path = previous_path


def build_authorization_diagnostic(env: Mapping[str, str] = os.environ) -> AuthorizationDiagnostic:
    client_id = _required_env(env, "SCHWAB_CLIENT_ID")
    callback_url = _required_env(env, "SCHWAB_APP_CALLBACK_URL")
    auth_module, package_version, auth_module_path = _load_schwab_py_auth_module()

    auth_context = auth_module.get_auth_context(client_id, callback_url)
    authorization_url = str(auth_context.authorization_url)
    if not authorization_url.startswith(f"{SCHWAB_AUTHORIZE_URL}?"):
        raise RuntimeError(f"schwab-py produced an unexpected Schwab authorize URL: {authorization_url}")

    return AuthorizationDiagnostic(
        authorization_url=authorization_url,
        state=str(auth_context.state or ""),
        package_name=SCHWAB_PY_DISTRIBUTION,
        package_version=package_version,
        auth_module_path=auth_module_path,
        reference_url=SCHWAB_PY_AUTH_REFERENCE_URL,
    )


def build_authorization_url(env: Mapping[str, str] = os.environ) -> str:
    return build_authorization_diagnostic(env).authorization_url


def format_request(request: httpx.Request) -> str:
    body = request.content.decode("utf-8", errors="replace")
    lines = [
        f"{request.method} {request.url} HTTP/1.1",
        *[f"{name}: {value}" for name, value in request.headers.multi_items()],
        "",
    ]
    if body:
        lines.append(body)
    return "\n".join(lines)


def format_response(response: httpx.Response) -> str:
    lines = [
        f"HTTP/1.1 {response.status_code} {response.reason_phrase}".rstrip(),
        *[f"{name}: {value}" for name, value in response.headers.multi_items()],
        "",
    ]
    if response.text:
        lines.append(response.text)
    return "\n".join(lines)


def print_authorization_diagnostic(diagnostic: AuthorizationDiagnostic) -> None:
    print("----- SCHWAB-PY AUTH REFERENCE -----")
    print(f"reference_url: {diagnostic.reference_url}")
    print(f"package: {diagnostic.package_name}=={diagnostic.package_version}")
    print(f"auth_module: {diagnostic.auth_module_path}")
    print(f"authorization_url: {diagnostic.authorization_url}")
    print(f"state: {diagnostic.state or '<missing>'}")


def run(*, http_client: httpx.Client | None = None, env: Mapping[str, str] = os.environ) -> None:
    diagnostic = build_authorization_diagnostic(env)
    print_authorization_diagnostic(diagnostic)

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=httpx.Timeout(20.0), follow_redirects=False, trust_env=False)

    try:
        request = client.build_request("GET", diagnostic.authorization_url)
        print("----- REQUEST -----")
        print(format_request(request))

        response = client.send(request)
        print("----- RESPONSE -----")
        print(format_response(response))
    finally:
        if owns_client:
            client.close()


def main() -> int:
    load_env()
    try:
        run()
    except (RuntimeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
