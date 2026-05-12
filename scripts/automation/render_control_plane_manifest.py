from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Iterable

import yaml


_PLACEHOLDER_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)\}")
_QUOTED_PLACEHOLDER_PATTERN = re.compile(r'(["\'])\$\{([A-Z0-9_]+)\}\1')
_OPTIONAL_EMPTY_PLACEHOLDER_NAMES = {
    "API_PUBLIC_BASE_URL",
    "BROKER_CONNECTION_AUTH_LINK_BASE_URL",
    "ETRADE_CALLBACK_URL",
    "NOTIFICATIONS_APP_BASE_URL",
    "SCHWAB_APP_CALLBACK_URL",
    "AZURE_OPENAI_ENDPOINT",
}
_AI_RELAY_SECRET_BLOCK = (
    "    - name: ai-relay-api-key",
    '      value: "${AI_RELAY_API_KEY}"',
)
_AI_RELAY_ENV_BLOCK = (
    "      - name: AI_RELAY_API_KEY",
    "        secretRef: ai-relay-api-key",
)
_UI_PASSWORD_HASH_SECRET_BLOCK = (
    "    - name: ui-shared-password-hash",
    '      value: "${UI_SHARED_PASSWORD_HASH}"',
)
_UI_PASSWORD_HASH_ENV_BLOCK = (
    "      - name: UI_SHARED_PASSWORD_HASH",
    "        secretRef: ui-shared-password-hash",
)
_OPTIONAL_SECRET_ENV_BINDINGS = {
    "kalshi-demo-api-key-id": "KALSHI_DEMO_API_KEY_ID",
    "kalshi-demo-private-key-pem": "KALSHI_DEMO_PRIVATE_KEY_PEM",
    "kalshi-live-api-key-id": "KALSHI_LIVE_API_KEY_ID",
    "kalshi-live-private-key-pem": "KALSHI_LIVE_PRIVATE_KEY_PEM",
    "notifications-acs-connection-string": "NOTIFICATIONS_ACS_CONNECTION_STRING",
}
_SECRET_KEY_VAULT_URL_ENV_BY_NAME = {
    "azure-storage-connection-string": "AZURE_STORAGE_CONNECTION_STRING_KEY_VAULT_URL",
    "alpha-vantage-api-key": "ALPHA_VANTAGE_API_KEY_KEY_VAULT_URL",
    "massive-api-key": "MASSIVE_API_KEY_KEY_VAULT_URL",
    "quiver-api-key": "QUIVER_API_KEY_KEY_VAULT_URL",
    "backtest-pg-dsn": "POSTGRES_DSN_KEY_VAULT_URL",
    "alpaca-paper-api-key-id": "ALPACA_PAPER_API_KEY_ID_KEY_VAULT_URL",
    "alpaca-paper-secret-key": "ALPACA_PAPER_SECRET_KEY_KEY_VAULT_URL",
    "alpaca-live-api-key-id": "ALPACA_LIVE_API_KEY_ID_KEY_VAULT_URL",
    "alpaca-live-secret-key": "ALPACA_LIVE_SECRET_KEY_KEY_VAULT_URL",
    "kalshi-demo-api-key-id": "KALSHI_DEMO_API_KEY_ID_KEY_VAULT_URL",
    "kalshi-demo-private-key-pem": "KALSHI_DEMO_PRIVATE_KEY_PEM_KEY_VAULT_URL",
    "kalshi-live-api-key-id": "KALSHI_LIVE_API_KEY_ID_KEY_VAULT_URL",
    "kalshi-live-private-key-pem": "KALSHI_LIVE_PRIVATE_KEY_PEM_KEY_VAULT_URL",
    "etrade-sandbox-consumer-key": "ETRADE_SANDBOX_CONSUMER_KEY_KEY_VAULT_URL",
    "etrade-sandbox-consumer-secret": "ETRADE_SANDBOX_CONSUMER_SECRET_KEY_VAULT_URL",
    "etrade-live-consumer-key": "ETRADE_LIVE_CONSUMER_KEY_KEY_VAULT_URL",
    "etrade-live-consumer-secret": "ETRADE_LIVE_CONSUMER_SECRET_KEY_VAULT_URL",
    "schwab-client-id": "SCHWAB_CLIENT_ID_KEY_VAULT_URL",
    "schwab-client-secret": "SCHWAB_CLIENT_SECRET_KEY_VAULT_URL",
    "ai-relay-api-key": "AI_RELAY_API_KEY_KEY_VAULT_URL",
    "api-auth-session-secret-keys": "API_AUTH_SESSION_SECRET_KEYS_KEY_VAULT_URL",
    "notifications-acs-connection-string": "NOTIFICATIONS_ACS_CONNECTION_STRING_KEY_VAULT_URL",
}


def _remove_exact_block(lines: list[str], block: Iterable[str]) -> list[str]:
    block_lines = list(block)
    block_size = len(block_lines)
    rendered: list[str] = []
    index = 0

    while index < len(lines):
        if lines[index : index + block_size] == block_lines:
            index += block_size
            continue
        rendered.append(lines[index])
        index += 1

    return rendered


def _render_placeholders(template: str, env: dict[str, str]) -> str:
    def replace_quoted(match: re.Match[str]) -> str:
        return _render_yaml_scalar(match.group(2), env, fallback=match.group(0))

    rendered = _QUOTED_PLACEHOLDER_PATTERN.sub(replace_quoted, template)

    def replace_remaining(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in env:
            return match.group(0)
        value = _normalize_quoted_scalar_env_value(
            _normalize_optional_placeholder_env_value(name, env[name])
        )
        quote_context = _placeholder_quote_context(rendered, match.start(), match.end())
        if quote_context == '"':
            return json.dumps(value)[1:-1]
        if quote_context == "'":
            return value.replace("'", "''")
        return json.dumps(value)

    return _PLACEHOLDER_PATTERN.sub(replace_remaining, rendered)


def _placeholder_quote_context(text: str, start: int, end: int) -> str:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    prefix = text[line_start:start]
    suffix = text[end:line_end]

    for quote in ('"', "'"):
        prefix_count = 0
        index = 0
        while index < len(prefix):
            if prefix[index] == quote and (quote == "'" or index == 0 or prefix[index - 1] != "\\"):
                prefix_count += 1
            index += 1
        if prefix_count % 2 == 1 and quote in suffix:
            return quote
    return ""


def _normalize_quoted_scalar_env_value(value: str) -> str:
    candidate = value.strip()
    if len(candidate) < 2:
        return value

    quote = candidate[0]
    if quote not in {'"', "'"} or candidate[-1] != quote:
        return value

    inner = candidate[1:-1].strip()
    if not inner or "\n" in inner or inner[:1] in "{[":
        return value

    return inner


def _normalize_optional_placeholder_env_value(name: str, value: str) -> str:
    candidate = value.strip()
    if name in _OPTIONAL_EMPTY_PLACEHOLDER_NAMES and candidate == f"${{{name}}}":
        return ""
    return value


def _render_yaml_scalar(name: str, env: dict[str, str], *, fallback: str) -> str:
    if name not in env:
        return fallback
    value = _normalize_optional_placeholder_env_value(name, env[name])
    return json.dumps(_normalize_quoted_scalar_env_value(value))


def _validate_rendered_manifest(rendered: str) -> None:
    unresolved = sorted(set(_PLACEHOLDER_PATTERN.findall(rendered)))
    if unresolved:
        joined = ", ".join(unresolved)
        raise ValueError(f"Rendered manifest contains unresolved placeholders: {joined}")
    try:
        loaded = yaml.safe_load(rendered)
    except yaml.YAMLError as exc:
        raise ValueError(f"Rendered manifest is invalid YAML: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ValueError("Rendered manifest must parse into a YAML mapping.")


def _apply_key_vault_secret_refs(rendered: str, env: dict[str, str]) -> str:
    secret_url_envs = {
        secret_name: env_name
        for secret_name, env_name in _SECRET_KEY_VAULT_URL_ENV_BY_NAME.items()
        if env.get(env_name, "").strip()
    }
    if not secret_url_envs:
        return rendered

    runtime_identity = env.get("API_RUNTIME_IDENTITY_RESOURCE_ID", "").strip()
    if not runtime_identity:
        raise ValueError(
            "API_RUNTIME_IDENTITY_RESOURCE_ID is required when Container App secrets use Key Vault refs."
        )

    loaded = yaml.safe_load(rendered)
    if not isinstance(loaded, dict):
        raise ValueError("Rendered manifest must parse into a YAML mapping.")

    secrets = (
        loaded.get("properties", {})
        .get("configuration", {})
        .get("secrets", [])
    )
    if not isinstance(secrets, list):
        raise ValueError("Rendered manifest properties.configuration.secrets must be a YAML sequence.")

    changed = False
    for entry in secrets:
        if not isinstance(entry, dict):
            continue
        secret_name = str(entry.get("name") or "").strip()
        env_name = secret_url_envs.get(secret_name)
        if not env_name:
            continue
        entry.pop("value", None)
        entry["keyVaultUrl"] = _normalize_quoted_scalar_env_value(env[env_name].strip())
        entry["identity"] = runtime_identity
        changed = True

    if not changed:
        return rendered

    dumped = yaml.safe_dump(loaded, sort_keys=False)
    return dumped if rendered.endswith("\n") else dumped.rstrip("\n")


def _remove_empty_optional_secret_bindings(rendered: str) -> str:
    loaded = yaml.safe_load(rendered)
    if not isinstance(loaded, dict):
        raise ValueError("Rendered manifest must parse into a YAML mapping.")

    configuration = loaded.get("properties", {}).get("configuration", {})
    secrets = configuration.get("secrets", [])
    if not isinstance(secrets, list):
        raise ValueError("Rendered manifest properties.configuration.secrets must be a YAML sequence.")

    removed_secret_names: set[str] = set()
    kept_secrets: list[object] = []
    for entry in secrets:
        if not isinstance(entry, dict):
            kept_secrets.append(entry)
            continue
        secret_name = str(entry.get("name") or "").strip()
        if secret_name not in _OPTIONAL_SECRET_ENV_BINDINGS:
            kept_secrets.append(entry)
            continue
        has_value = bool(str(entry.get("value") or "").strip())
        has_key_vault_ref = bool(str(entry.get("keyVaultUrl") or "").strip())
        if has_value or has_key_vault_ref:
            kept_secrets.append(entry)
            continue
        removed_secret_names.add(secret_name)

    if not removed_secret_names:
        return rendered

    configuration["secrets"] = kept_secrets
    containers = loaded.get("properties", {}).get("template", {}).get("containers", [])
    if isinstance(containers, list):
        for container in containers:
            if not isinstance(container, dict):
                continue
            env_entries = container.get("env", [])
            if not isinstance(env_entries, list):
                continue
            container["env"] = [
                entry
                for entry in env_entries
                if not (
                    isinstance(entry, dict)
                    and str(entry.get("secretRef") or "").strip() in removed_secret_names
                )
            ]

    dumped = yaml.safe_dump(loaded, sort_keys=False)
    return dumped if rendered.endswith("\n") else dumped.rstrip("\n")


def render_control_plane_manifest(template: str, env: dict[str, str]) -> str:
    ai_relay_enabled = env.get("AI_RELAY_ENABLED", "").strip().lower() == "true"
    ai_relay_provider = (env.get("AI_RELAY_PROVIDER", "").strip().lower() or "openai")
    ai_relay_api_key = env.get("AI_RELAY_API_KEY", "").strip()
    ai_relay_key_vault_url = env.get("AI_RELAY_API_KEY_KEY_VAULT_URL", "").strip()
    azure_openai_endpoint = env.get("AZURE_OPENAI_ENDPOINT", "").strip()
    ui_auth_provider = env.get("UI_AUTH_PROVIDER", "").strip().lower()
    break_glass_enabled = (
        env.get("UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED", "").strip().lower() == "true"
    )
    ui_shared_password_hash = env.get("UI_SHARED_PASSWORD_HASH", "").strip()
    break_glass_roles = env.get("UI_BREAK_GLASS_PASSWORD_ROLES", "").strip()
    break_glass_allowed_cidrs = env.get(
        "UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS", ""
    ).strip()
    break_glass_expires_at = env.get("UI_BREAK_GLASS_PASSWORD_EXPIRES_AT", "").strip()
    session_mode = env.get("API_AUTH_SESSION_MODE", "").strip().lower()

    if ai_relay_provider not in {"openai", "azure_openai"}:
        raise ValueError("AI_RELAY_PROVIDER must be one of: azure_openai, openai.")
    if ai_relay_enabled and ai_relay_provider == "openai" and not (ai_relay_api_key or ai_relay_key_vault_url):
        raise ValueError(
            "AI_RELAY_ENABLED=true and AI_RELAY_PROVIDER=openai but secret AI_RELAY_API_KEY is missing or empty."
        )
    if ai_relay_enabled and ai_relay_provider == "azure_openai" and not azure_openai_endpoint:
        raise ValueError(
            "AI_RELAY_ENABLED=true and AI_RELAY_PROVIDER=azure_openai but AZURE_OPENAI_ENDPOINT is missing or empty."
        )
    if break_glass_enabled and ui_auth_provider != "password":
        raise ValueError(
            "UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED=true requires UI_AUTH_PROVIDER=password."
        )
    if ui_auth_provider == "password":
        if not break_glass_enabled:
            raise ValueError(
                "UI_AUTH_PROVIDER=password requires UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED=true."
            )
        if session_mode != "cookie":
            raise ValueError(
                "UI_AUTH_PROVIDER=password requires API_AUTH_SESSION_MODE=cookie."
            )
        if not ui_shared_password_hash:
            raise ValueError(
                "UI_AUTH_PROVIDER=password but secret UI_SHARED_PASSWORD_HASH is missing or empty."
            )
        if not break_glass_roles:
            raise ValueError(
                "UI_AUTH_PROVIDER=password requires UI_BREAK_GLASS_PASSWORD_ROLES."
            )
        if not break_glass_allowed_cidrs:
            raise ValueError(
                "UI_AUTH_PROVIDER=password requires UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS."
            )
        if not break_glass_expires_at:
            raise ValueError(
                "UI_AUTH_PROVIDER=password requires UI_BREAK_GLASS_PASSWORD_EXPIRES_AT."
            )

    lines = template.splitlines()
    if not (ai_relay_api_key or ai_relay_key_vault_url):
        lines = _remove_exact_block(lines, _AI_RELAY_SECRET_BLOCK)
        lines = _remove_exact_block(lines, _AI_RELAY_ENV_BLOCK)
    if not ui_shared_password_hash:
        lines = _remove_exact_block(lines, _UI_PASSWORD_HASH_SECRET_BLOCK)
        lines = _remove_exact_block(lines, _UI_PASSWORD_HASH_ENV_BLOCK)

    rendered = _render_placeholders("\n".join(lines), env)
    if template.endswith("\n"):
        rendered += "\n"
    rendered = _apply_key_vault_secret_refs(rendered, env)
    rendered = _remove_empty_optional_secret_bindings(rendered)
    _validate_rendered_manifest(rendered)
    return rendered


def main() -> int:
    parser = argparse.ArgumentParser(description="Render the control-plane Container App manifest.")
    parser.add_argument("--template", required=True, type=Path, help="Path to the manifest template.")
    parser.add_argument("--output", required=True, type=Path, help="Path to the rendered manifest.")
    args = parser.parse_args()

    template = args.template.read_text(encoding="utf-8")
    try:
        rendered = render_control_plane_manifest(template, dict(os.environ))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    args.output.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
