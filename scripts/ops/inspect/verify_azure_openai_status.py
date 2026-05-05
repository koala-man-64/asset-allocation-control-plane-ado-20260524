#!/usr/bin/env python3
"""Local Azure OpenAI data-plane smoke test.

The script uses Azure CLI authentication and Microsoft Entra data-plane auth.
It never reads or prints Azure OpenAI API keys, which is intentional because the
production resource has local key auth disabled.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

DEFAULT_RESOURCE_GROUP = "AssetAllocationRG"
DEFAULT_AZURE_OPENAI_ACCOUNT_NAME = "asset-allocation-openai"
DEFAULT_DEPLOYMENT = "gpt-5.4-mini"
DEFAULT_TOKEN_SCOPE = "https://cognitiveservices.azure.com/.default"
DEFAULT_PROMPT = "Return only the single word ok."

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OPERATOR_PROJECT = Path.home() / "Projects" / "asset-allocation-control-plane"
DEFAULT_ENV_PATHS = (
    ROOT / ".env",
    ROOT / ".env.web",
    DEFAULT_OPERATOR_PROJECT / ".env",
    DEFAULT_OPERATOR_PROJECT / ".env.web",
)


class SmokeError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        stage: str,
        remediation: Sequence[str] = (),
        detail: str = "",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.remediation = tuple(remediation)
        self.detail = detail
        self.http_status = http_status


@dataclass(frozen=True)
class EnvSnapshot:
    loaded_paths: tuple[Path, ...]
    values: dict[str, str]


@dataclass(frozen=True)
class AzureOpenAIConfig:
    resource_group: str
    account_name: str
    endpoint: str
    deployment: str
    token_scope: str
    resource_id: str = ""
    tenant_id: str = ""
    signed_in_user: str = ""
    signed_in_user_object_id: str = ""
    provisioning_state: str = ""
    public_network_access: str = ""
    disable_local_auth: bool | None = None
    deployment_state: str = ""
    model_name: str = ""
    model_version: str = ""


@dataclass(frozen=True)
class ResponsesSmokeResult:
    response_id: str
    response_status: str
    model: str
    output_text: str
    elapsed_ms: int


def _strip(value: object) -> str:
    return str(value or "").strip()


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


def load_effective_env(paths: Sequence[Path], *, base_env: Mapping[str, str] | None = None) -> EnvSnapshot:
    merged = dict(base_env if base_env is not None else os.environ)
    loaded_paths: list[Path] = []

    for path in _existing_unique_paths(paths):
        loaded_paths.append(path)
        values = dotenv_values(path)
        for key, value in values.items():
            merged[str(key)] = "" if value is None else str(value)

    return EnvSnapshot(loaded_paths=tuple(loaded_paths), values=merged)


def _env_first(env: Mapping[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = _strip(env.get(name))
        if value:
            return value
    return default


def _redact_command(args: Sequence[str]) -> str:
    redacted: list[str] = []
    for value in args:
        text = str(value)
        if len(text) > 80 and "." in text:
            redacted.append("<redacted>")
        else:
            redacted.append(text)
    return " ".join(redacted)


def _resolve_az_executable() -> str:
    for name in ("az", "az.cmd", "az.exe"):
        path = shutil.which(name)
        if path:
            return path
    raise SmokeError(
        "Azure CLI was not found on PATH.",
        stage="azure-cli",
        remediation=("Install Azure CLI, then run `az login`.",),
    )


def run_az(args: Sequence[str], *, timeout_seconds: float = 60.0) -> str:
    command = [_resolve_az_executable(), *args]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise SmokeError(
            f"Azure CLI command timed out: {_redact_command(command)}",
            stage="azure-cli",
            detail=_strip(exc.stderr),
        ) from exc

    if completed.returncode != 0:
        raise SmokeError(
            f"Azure CLI command failed: {_redact_command(command)}",
            stage="azure-cli",
            detail=_strip(completed.stderr) or _strip(completed.stdout),
            remediation=("Run `az login` for the target tenant and retry.",),
        )
    return completed.stdout.strip()


def run_az_json(args: Sequence[str], *, timeout_seconds: float = 60.0) -> dict[str, Any]:
    text = run_az([*args, "-o", "json"], timeout_seconds=timeout_seconds)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SmokeError(
            "Azure CLI returned non-JSON output.",
            stage="azure-cli",
            detail=text[:500],
        ) from exc
    if not isinstance(payload, dict):
        raise SmokeError(
            "Azure CLI returned an unexpected JSON shape.",
            stage="azure-cli",
            detail=type(payload).__name__,
        )
    return payload


def _build_responses_url(endpoint: str) -> str:
    return f"{endpoint.strip().rstrip('/')}/openai/v1/responses"


def extract_output_text(response: Mapping[str, Any]) -> str:
    direct = _strip(response.get("output_text"))
    if direct:
        return direct

    chunks: list[str] = []
    output_items = response.get("output")
    if not isinstance(output_items, list):
        return ""
    for item in output_items:
        if not isinstance(item, Mapping):
            continue
        content_items = item.get("content")
        if not isinstance(content_items, list):
            continue
        for content in content_items:
            if not isinstance(content, Mapping):
                continue
            content_type = _strip(content.get("type")).lower()
            if content_type in {"output_text", "text"}:
                chunks.append(_strip(content.get("text")))
    return "".join(chunks)


def format_rbac_remediation(config: AzureOpenAIConfig) -> tuple[str, ...]:
    assignee = config.signed_in_user_object_id or "<signed-in-user-object-id>"
    scope = config.resource_id or "<azure-openai-resource-id>"
    tenant = config.tenant_id or "<tenant-id>"
    return (
        "Grant the local caller Azure OpenAI data-plane access, then sign in again:",
        (
            "az role assignment create "
            f"--assignee {assignee} "
            '--role "Cognitive Services OpenAI User" '
            f"--scope {scope}"
        ),
        "az logout",
        f"az login --tenant {tenant} --scope {config.token_scope}",
    )


def _http_error_body(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def _post_json(url: str, *, token: str, payload: Mapping[str, Any], timeout_seconds: float) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = _http_error_body(exc)
        raise SmokeError(
            f"Azure OpenAI Responses API returned HTTP {exc.code}.",
            stage="responses-api",
            http_status=int(exc.code),
            detail=body[:1000],
        ) from exc
    except urllib.error.URLError as exc:
        raise SmokeError(
            "Azure OpenAI endpoint could not be reached.",
            stage="responses-api",
            detail=str(exc.reason),
            remediation=("Confirm public network access or private network connectivity from this machine.",),
        ) from exc

    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SmokeError(
            "Azure OpenAI Responses API returned non-JSON output.",
            stage="responses-api",
            detail=raw[:1000],
        ) from exc
    if not isinstance(decoded, dict):
        raise SmokeError(
            "Azure OpenAI Responses API returned an unexpected JSON shape.",
            stage="responses-api",
            detail=type(decoded).__name__,
        )
    return decoded


def _resolve_config(args: argparse.Namespace, env: Mapping[str, str]) -> AzureOpenAIConfig:
    timeout_seconds = float(args.timeout_seconds)
    resource_group = args.resource_group or _env_first(env, "AZURE_OPENAI_RESOURCE_GROUP", "RESOURCE_GROUP", default=DEFAULT_RESOURCE_GROUP)
    account_name = args.account_name or _env_first(
        env,
        "AZURE_OPENAI_ACCOUNT_NAME",
        "AZURE_OPENAI_RESOURCE_NAME",
        default=DEFAULT_AZURE_OPENAI_ACCOUNT_NAME,
    )
    deployment = args.deployment or _env_first(
        env,
        "AZURE_OPENAI_DEPLOYMENT",
        "AZURE_OPENAI_DEPLOYMENT_NAME",
        "AI_RELAY_MODEL",
        default=DEFAULT_DEPLOYMENT,
    )
    endpoint = args.endpoint or _env_first(env, "AZURE_OPENAI_ENDPOINT")

    account_payload: dict[str, Any] = {}
    if not endpoint or not args.skip_arm:
        account_payload = run_az_json(
            [
                "cognitiveservices",
                "account",
                "show",
                "--resource-group",
                resource_group,
                "--name",
                account_name,
            ],
            timeout_seconds=timeout_seconds,
        )
        endpoint = endpoint or _strip(account_payload.get("properties", {}).get("endpoint"))

    if not endpoint:
        raise SmokeError(
            "Azure OpenAI endpoint could not be resolved.",
            stage="configuration",
            remediation=("Pass --endpoint or set AZURE_OPENAI_ENDPOINT.",),
        )

    deployment_payload: dict[str, Any] = {}
    if not args.skip_arm:
        deployment_payload = run_az_json(
            [
                "cognitiveservices",
                "account",
                "deployment",
                "show",
                "--resource-group",
                resource_group,
                "--name",
                account_name,
                "--deployment-name",
                deployment,
            ],
            timeout_seconds=timeout_seconds,
        )

    account_properties = account_payload.get("properties", {}) if isinstance(account_payload.get("properties"), dict) else {}
    deployment_properties = (
        deployment_payload.get("properties", {}) if isinstance(deployment_payload.get("properties"), dict) else {}
    )
    deployment_model = deployment_properties.get("model", {}) if isinstance(deployment_properties.get("model"), dict) else {}
    account = run_az_json(["account", "show"], timeout_seconds=timeout_seconds)
    signed_in_user: dict[str, Any] = {}
    try:
        signed_in_user = run_az_json(["ad", "signed-in-user", "show"], timeout_seconds=timeout_seconds)
    except SmokeError:
        signed_in_user = {}

    return AzureOpenAIConfig(
        resource_group=resource_group,
        account_name=account_name,
        endpoint=endpoint,
        deployment=deployment,
        token_scope=args.token_scope or _env_first(env, "AZURE_OPENAI_TOKEN_SCOPE", default=DEFAULT_TOKEN_SCOPE),
        resource_id=_strip(account_payload.get("id")),
        tenant_id=_strip(account.get("tenantId")),
        signed_in_user=_strip(account.get("user", {}).get("name") if isinstance(account.get("user"), dict) else ""),
        signed_in_user_object_id=_strip(signed_in_user.get("id")),
        provisioning_state=_strip(account_properties.get("provisioningState")),
        public_network_access=_strip(account_properties.get("publicNetworkAccess")),
        disable_local_auth=account_properties.get("disableLocalAuth") if "disableLocalAuth" in account_properties else None,
        deployment_state=_strip(deployment_properties.get("provisioningState")),
        model_name=_strip(deployment_model.get("name")),
        model_version=_strip(deployment_model.get("version")),
    )


def _mint_access_token(config: AzureOpenAIConfig, *, timeout_seconds: float) -> str:
    token = run_az(
        [
            "account",
            "get-access-token",
            "--scope",
            config.token_scope,
            "--query",
            "accessToken",
            "-o",
            "tsv",
            "--only-show-errors",
        ],
        timeout_seconds=timeout_seconds,
    )
    if not token:
        raise SmokeError(
            "Azure CLI returned an empty access token.",
            stage="token",
            remediation=(f"Run `az login --tenant {config.tenant_id or '<tenant-id>'} --scope {config.token_scope}`.",),
        )
    return token


def run_responses_smoke(config: AzureOpenAIConfig, *, prompt: str, timeout_seconds: float) -> ResponsesSmokeResult:
    token = _mint_access_token(config, timeout_seconds=timeout_seconds)
    request_payload = {
        "model": config.deployment,
        "input": prompt,
        "max_output_tokens": 32,
        "store": False,
    }
    started = time.perf_counter()
    try:
        response_payload = _post_json(
            _build_responses_url(config.endpoint),
            token=token,
            payload=request_payload,
            timeout_seconds=timeout_seconds,
        )
    except SmokeError as exc:
        if exc.http_status == 401:
            raise SmokeError(
                "Azure OpenAI rejected the local caller with 401 Unauthorized.",
                stage=exc.stage,
                http_status=exc.http_status,
                detail=exc.detail,
                remediation=format_rbac_remediation(config),
            ) from exc
        raise
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    return ResponsesSmokeResult(
        response_id=_strip(response_payload.get("id")),
        response_status=_strip(response_payload.get("status")),
        model=_strip(response_payload.get("model")),
        output_text=extract_output_text(response_payload),
        elapsed_ms=elapsed_ms,
    )


def _print_loaded_env(snapshot: EnvSnapshot) -> None:
    if not snapshot.loaded_paths:
        print("Loaded env files: none")
        return
    print("Loaded env files:")
    for path in snapshot.loaded_paths:
        print(f"  - {path}")


def _print_config(config: AzureOpenAIConfig) -> None:
    print("Azure OpenAI target:")
    print(f"  account:              {config.account_name}")
    print(f"  resource group:       {config.resource_group}")
    print(f"  endpoint:             {config.endpoint}")
    print(f"  deployment:           {config.deployment}")
    print(f"  token scope:          {config.token_scope}")
    if config.signed_in_user:
        print(f"  signed-in user:       {config.signed_in_user}")
    if config.provisioning_state:
        print(f"  provisioning state:   {config.provisioning_state}")
    if config.public_network_access:
        print(f"  public network:       {config.public_network_access}")
    if config.disable_local_auth is not None:
        print(f"  local key auth:       {'disabled' if config.disable_local_auth else 'enabled'}")
    if config.deployment_state:
        model = config.model_name or config.deployment
        version = f" version={config.model_version}" if config.model_version else ""
        print(f"  deployment state:     {config.deployment_state} model={model}{version}")
    print()


def _print_result(result: ResponsesSmokeResult) -> None:
    print("[PASS] Azure OpenAI Responses API completed")
    print(f"  response id:          {result.response_id or '<not returned>'}")
    print(f"  response status:      {result.response_status or '<not returned>'}")
    print(f"  model:                {result.model or '<not returned>'}")
    print(f"  elapsed:              {result.elapsed_ms} ms")
    print(f"  output:               {result.output_text or '<empty>'}")


def _failure_payload(config: AzureOpenAIConfig | None, exc: SmokeError) -> dict[str, Any]:
    return {
        "status": "failed",
        "stage": exc.stage,
        "message": str(exc),
        "httpStatus": exc.http_status,
        "detail": exc.detail,
        "remediation": list(exc.remediation),
        "target": {
            "resourceGroup": config.resource_group if config else "",
            "accountName": config.account_name if config else "",
            "endpoint": config.endpoint if config else "",
            "deployment": config.deployment if config else "",
            "tokenScope": config.token_scope if config else "",
        },
    }


def _success_payload(config: AzureOpenAIConfig, result: ResponsesSmokeResult) -> dict[str, Any]:
    return {
        "status": "ok",
        "target": {
            "resourceGroup": config.resource_group,
            "accountName": config.account_name,
            "endpoint": config.endpoint,
            "deployment": config.deployment,
            "tokenScope": config.token_scope,
            "provisioningState": config.provisioning_state,
            "publicNetworkAccess": config.public_network_access,
            "disableLocalAuth": config.disable_local_auth,
            "deploymentState": config.deployment_state,
            "modelName": config.model_name,
            "modelVersion": config.model_version,
        },
        "response": {
            "id": result.response_id,
            "status": result.response_status,
            "model": result.model,
            "elapsedMs": result.elapsed_ms,
            "outputText": result.output_text,
        },
    }


def _parse_env_paths(values: Sequence[str]) -> tuple[Path, ...]:
    if not values:
        return DEFAULT_ENV_PATHS
    return tuple(Path(value) for value in values)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify local access to the Azure OpenAI Responses API using Azure CLI auth.",
    )
    parser.add_argument("--resource-group", help=f"Azure resource group (default: env RESOURCE_GROUP or {DEFAULT_RESOURCE_GROUP}).")
    parser.add_argument(
        "--account-name",
        help=f"Azure OpenAI account name (default: env AZURE_OPENAI_ACCOUNT_NAME or {DEFAULT_AZURE_OPENAI_ACCOUNT_NAME}).",
    )
    parser.add_argument("--endpoint", help="Azure OpenAI endpoint, e.g. https://asset-allocation-openai.openai.azure.com/.")
    parser.add_argument(
        "--deployment",
        help=f"Azure OpenAI deployment name (default: env AZURE_OPENAI_DEPLOYMENT, AI_RELAY_MODEL, or {DEFAULT_DEPLOYMENT}).",
    )
    parser.add_argument(
        "--token-scope",
        default="",
        help=f"Entra token scope (default: env AZURE_OPENAI_TOKEN_SCOPE or {DEFAULT_TOKEN_SCOPE}).",
    )
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="Prompt used for the smoke request.")
    parser.add_argument("--timeout-seconds", type=float, default=60.0, help="HTTP and Azure CLI timeout in seconds.")
    parser.add_argument(
        "--env-file",
        action="append",
        default=[],
        help="Env file to load. Repeat to override the default .env/.env.web search list.",
    )
    parser.add_argument(
        "--skip-arm",
        action="store_true",
        help="Skip ARM resource/deployment lookup and use only explicit/env endpoint and deployment values.",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    snapshot = load_effective_env(_parse_env_paths(args.env_file))
    config: AzureOpenAIConfig | None = None

    try:
        config = _resolve_config(args, snapshot.values)
        result = run_responses_smoke(config, prompt=args.prompt, timeout_seconds=args.timeout_seconds)
    except SmokeError as exc:
        if args.json:
            print(json.dumps(_failure_payload(config, exc), indent=2))
        else:
            _print_loaded_env(snapshot)
            if config is not None:
                print()
                _print_config(config)
            print(f"[FAIL] {exc}")
            if exc.detail:
                print(f"  detail: {exc.detail}")
            if exc.remediation:
                print("  remediation:")
                for line in exc.remediation:
                    print(f"    {line}")
        return 1

    if args.json:
        print(json.dumps(_success_payload(config, result), indent=2))
        return 0

    _print_loaded_env(snapshot)
    print()
    _print_config(config)
    _print_result(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
