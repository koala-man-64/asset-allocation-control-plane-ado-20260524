from __future__ import annotations

import argparse
import json
from pathlib import Path
import tomllib

import pytest
import yaml

from scripts.workflows.validate_latest_release_image import validate


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _write_release_validator_inputs(tmp_path: Path) -> tuple[Path, Path]:
    release_sha = "a" * 40
    digest = "sha256:" + "b" * 64
    manifest_path = tmp_path / "release-manifest.json"
    metadata_path = tmp_path / "acr-metadata.json"
    manifest_path.write_text(
        json.dumps(
            {
                "repo": "owner/repo",
                "git_sha": release_sha,
                "artifact_kind": "container-image",
                "artifact_ref": f"registry.azurecr.io/asset-allocation-api:{release_sha}",
                "image_digest": f"registry.azurecr.io/asset-allocation-api@{digest}",
                "contracts_version": "3.17.0",
                "runtime_common_version": "2.8.0",
                "control_plane_version": "1.6.0",
                "version_matrix": {
                    "contracts": "3.17.0",
                    "runtime_common": "2.8.0",
                    "control_plane": "1.6.0",
                },
            }
        ),
        encoding="utf-8",
    )
    metadata_path.write_text(
        json.dumps({"digest": digest, "tags": [release_sha]}),
        encoding="utf-8",
    )
    return manifest_path, metadata_path


def _validator_args(tmp_path: Path, **overrides: str) -> argparse.Namespace:
    manifest_path, metadata_path = _write_release_validator_inputs(tmp_path)
    args = {
        "manifest": manifest_path,
        "acr_metadata": metadata_path,
        "github_repository": "owner/repo",
        "acr_login_server": "registry.azurecr.io",
        "image_repository": "asset-allocation-api",
        "latest_release_run_id": "123",
        "latest_release_sha": "a" * 40,
        "event_name": "repository_dispatch",
        "dispatch_image_digest": "registry.azurecr.io/asset-allocation-api@sha256:" + "b" * 64,
        "dispatch_contracts_version": "3.17.0",
        "dispatch_reason": "release dispatch",
        "manual_reason": "",
        "selected_image_digest": "",
        "allow_rollback": False,
    }
    args.update(overrides)
    return argparse.Namespace(**args)


def test_latest_release_image_validator_rejects_stale_dispatch_digest(tmp_path: Path) -> None:
    stale_digest = "registry.azurecr.io/asset-allocation-api@sha256:" + "c" * 64
    with pytest.raises(SystemExit, match="Stale deploy_runtime digest rejected"):
        validate(_validator_args(tmp_path, dispatch_image_digest=stale_digest))


def test_latest_release_image_validator_rejects_contract_version_mismatch(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="contracts_version does not match"):
        validate(_validator_args(tmp_path, dispatch_contracts_version="3.16.0"))


def test_control_plane_has_only_current_runtime_workflows() -> None:
    workflow_dir = repo_root() / ".github" / "workflows"
    expected = {
        "ci.yml",
        "deploy-prod.yml",
        "infra-shared-prod.yml",
        "release.yml",
        "security.yml",
    }
    assert {path.name for path in workflow_dir.glob("*.yml")} == expected


def test_deploy_setup_references_local_control_plane_bootstrap_paths() -> None:
    text = (repo_root() / "DEPLOYMENT_SETUP.md").read_text(encoding="utf-8")
    assert "..\\asset-allocation\\scripts\\provision_azure.ps1" not in text
    assert ".\\scripts\\ops\\provision\\provision_azure.ps1" in text
    assert ".\\scripts\\ops\\provision\\provision_entra_oidc.ps1" in text
    assert ".\\scripts\\ops\\validate\\validate_azure_permissions.ps1" in text


def _load_dependabot_config() -> dict[str, object]:
    text = (repo_root() / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


def _resolve_dependabot_directory(directory: str) -> Path:
    normalized = directory.strip("/")
    return repo_root() / normalized if normalized else repo_root()


def _has_supported_manifest(target_dir: Path, ecosystem: str) -> bool:
    if ecosystem == "github-actions":
        workflow_dir = target_dir / ".github" / "workflows"
        return workflow_dir.is_dir() and any(workflow_dir.glob("*.yml"))
    if ecosystem == "pip":
        candidates = (
            "pyproject.toml",
            "requirements.txt",
            "requirements-dev.txt",
            "requirements.lock.txt",
            "requirements-dev.lock.txt",
        )
        return any((target_dir / candidate).exists() for candidate in candidates)
    if ecosystem == "npm":
        return (target_dir / "package.json").exists()
    if ecosystem == "docker":
        return any(target_dir.glob("Dockerfile*"))
    raise AssertionError(f"Unsupported dependabot ecosystem in repo test: {ecosystem}")


def test_dependabot_updates_only_reference_existing_manifests() -> None:
    config = _load_dependabot_config()
    updates = config["updates"]
    assert isinstance(updates, list)

    for update in updates:
        assert isinstance(update, dict)
        ecosystem = update["package-ecosystem"]
        directory = update["directory"]
        assert isinstance(ecosystem, str)
        assert isinstance(directory, str)

        target_dir = _resolve_dependabot_directory(directory)
        assert target_dir.exists(), f"Dependabot directory does not exist: {directory}"
        assert _has_supported_manifest(target_dir, ecosystem), (
            f"Dependabot ecosystem {ecosystem} does not have a supported manifest in {directory}"
        )


def test_dependabot_ignores_cross_repo_owned_python_runtime_bumps() -> None:
    config = _load_dependabot_config()
    updates = config["updates"]
    assert isinstance(updates, list)

    pip_updates = [
        update for update in updates if isinstance(update, dict) and update.get("package-ecosystem") == "pip"
    ]
    assert len(pip_updates) == 1

    ignored_dependencies = {
        entry["dependency-name"]
        for entry in pip_updates[0].get("ignore", [])
        if isinstance(entry, dict) and isinstance(entry.get("dependency-name"), str)
    }

    assert {"azure-identity", "pydantic"} <= ignored_dependencies


def test_ci_preserves_dependency_governance_gate() -> None:
    text = (repo_root() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "dependency-governance:" in text
    assert "python scripts/repo/dependency_governance.py check" in text


def test_ci_runs_architecture_and_facade_guards() -> None:
    text = (repo_root() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/architecture/test_python_module_boundaries.py" in text
    assert "tests/architecture/test_system_facade_guard.py" in text
    assert "tests/architecture/test_monitoring_facade_guard.py" in text
    assert "tests/test_deploy_manifests.py" in text


def test_ci_uses_shared_contract_artifact_gate() -> None:
    text = (repo_root() / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python scripts/automation/run_quality_gate.py contract-artifacts" in text
    assert "git diff --exit-code -- api/contracts" not in text


def test_release_workflow_runs_preflight_before_export_and_build() -> None:
    text = (repo_root() / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    ordered_markers = [
        "- name: Validate required release configuration",
        "- name: Resolve shared package versions",
        "- name: Verify shared package availability",
        "- name: Azure login",
        "- name: Validate release Azure prerequisites",
        "- name: Export contract artifacts",
        "- name: Build and push API image",
    ]
    positions = [text.index(marker) for marker in ordered_markers]
    assert positions == sorted(positions)
    assert "-Scenario Release" in text


def test_release_workflow_dispatches_control_plane_prod_and_defers_jobs() -> None:
    text = (repo_root() / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "- name: Validate release source branch" in text
    assert "- name: Dispatch released API image to control-plane prod deploy" in text
    assert 'gh api "repos/${GITHUB_REPOSITORY}/dispatches" \\' in text
    assert '"event_type": "deploy_runtime",' in text
    assert '"image_digest": "${IMAGE_DIGEST}"' in text
    assert '"release_run_id": "${GITHUB_RUN_ID}"' in text
    assert '"control_plane_sha": "${GITHUB_SHA}"' in text
    assert '"contracts_version": "${{ steps.shared.outputs.contracts_version }}"' in text
    assert '"rollback": "false"' in text
    assert '"reason": "release workflow ${GITHUB_RUN_ID} deploying ${GITHUB_SHA}"' in text
    assert '"release_git_sha": "${GITHUB_SHA}"' not in text
    assert "- name: Dispatch control-plane release to jobs" not in text
    assert 'echo "- Downstream dispatch: \\`deploy_runtime\\` to control-plane prod deploy"' in text
    assert 'echo "- Jobs dispatch: deferred to \\`deploy-prod.yml\\` after prod verification succeeds"' in text


def test_deploy_workflow_requires_manifest_run_or_guarded_rollback() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:\n    inputs:" in text
    assert "release_run_id:" in text
    assert "rollback:" in text
    assert "rollback_image_digest:" in text
    assert "rollback_control_plane_sha:" in text
    assert "rollback_reason:" in text
    assert ': "${DISPATCH_IMAGE_DIGEST:?repository_dispatch client_payload.image_digest is required}"' in text
    assert ': "${DISPATCH_CONTRACTS_VERSION:?repository_dispatch client_payload.contracts_version is required}"' in text
    assert ': "${DISPATCH_RELEASE_RUN_ID:?repository_dispatch client_payload.release_run_id is required}"' in text
    assert ': "${DISPATCH_CONTROL_PLANE_SHA:?repository_dispatch client_payload.control_plane_sha is required}"' in text
    assert ': "${DISPATCH_REASON:?repository_dispatch client_payload.reason is required}"' in text
    assert ': "${MANUAL_RELEASE_RUN_ID:?workflow_dispatch release_run_id is required for a normal deploy}"' in text
    assert ': "${MANUAL_ROLLBACK_IMAGE_DIGEST:?workflow_dispatch rollback_image_digest is required when rollback=true}"' in text
    assert ': "${MANUAL_ROLLBACK_CONTROL_PLANE_SHA:?workflow_dispatch rollback_control_plane_sha is required when rollback=true}"' in text
    assert ': "${MANUAL_ROLLBACK_REASON:?workflow_dispatch rollback_reason is required when rollback=true}"' in text
    assert "DISPATCH_RELEASE_GIT_SHA" not in text
    assert "python scripts/workflows/resolve_release_image_digest.py" in text
    assert "--artifact control-plane-release" in text
    assert '--image-repository "${RELEASE_IMAGE_REPOSITORY}"' in text
    assert '--run-id "${DISPATCH_RELEASE_RUN_ID}"' in text
    assert '--expected-digest "${DISPATCH_IMAGE_DIGEST}"' in text
    assert '--expected-git-sha "${DISPATCH_CONTROL_PLANE_SHA}"' in text
    assert '--run-id "${MANUAL_RELEASE_RUN_ID}"' in text
    assert '--expected-digest "${MANUAL_ROLLBACK_IMAGE_DIGEST}"' in text
    assert '--expected-git-sha "${MANUAL_ROLLBACK_CONTROL_PLANE_SHA}"' in text
    assert "--allow-rollback --max-age-days 14" in text
    assert "az acr repository show-manifests" not in text
    assert "-f per_page=1" not in text
    assert "az acr show" not in text
    assert "steps.azure.outputs.acr_login_server" not in text
    assert "ACR_LOGIN_SERVER: ${{ vars.ACR_LOGIN_SERVER }}" in text
    assert ': "${ACR_LOGIN_SERVER:?GitHub variable ACR_LOGIN_SERVER is required.}"' in text
    assert 'expected_prefix="${ACR_LOGIN_SERVER}/${RELEASE_IMAGE_REPOSITORY}@sha256:"' in text
    assert "API_DEPLOY_MANIFEST: ${{ vars.API_DEPLOY_MANIFEST || 'deploy/app_api.yaml' }}" in text
    assert "ALLOW_PUBLIC_API_INGRESS: ${{ vars.ALLOW_PUBLIC_API_INGRESS || 'false' }}" in text
    assert "OAUTH_CALLBACK_APP_NAME: ${{ vars.OAUTH_CALLBACK_APP_NAME || 'asset-allocation-oauth-callback' }}" in text
    assert "OAUTH_CALLBACK_DEPLOY_MANIFEST: ${{ vars.OAUTH_CALLBACK_DEPLOY_MANIFEST || 'deploy/app_oauth_callback.yaml' }}" in text
    assert "ENABLE_PUBLIC_OAUTH_CALLBACK: ${{ vars.ENABLE_PUBLIC_OAUTH_CALLBACK || 'false' }}" in text
    assert "ACA_NETWORK_SMOKE_JOB_NAME: ${{ vars.ACA_NETWORK_SMOKE_JOB_NAME || 'asset-allocation-network-smoke' }}" in text
    assert "python scripts/automation/render_control_plane_manifest.py \\" in text
    assert '--template "${API_DEPLOY_MANIFEST}" \\' in text
    assert '--template "${OAUTH_CALLBACK_DEPLOY_MANIFEST}" \\' in text
    assert 'Refusing public API ingress manifest without ALLOW_PUBLIC_API_INGRESS=true.' in text
    assert 'Unsupported API_DEPLOY_MANIFEST' in text
    assert "Unsupported OAUTH_CALLBACK_DEPLOY_MANIFEST" in text
    assert "--output rendered-control-plane.yaml" in text
    assert "--output rendered-oauth-callback.yaml" in text
    assert 'echo "Expected HTTP ${expected}, got ${actual}: $*" >&2' in text
    assert 'expect_status 200 "https://${fqdn}/config.js"' in text
    assert 'expect_status 401 "https://${fqdn}/api/openapi.json"' in text
    assert 'expect_status 401 "https://${fqdn}/api/docs"' in text
    assert 'az account get-access-token \\' in text
    assert 'raw_api_oidc_audience="${API_OIDC_AUDIENCE}"' in text
    assert 'deploy_smoke_scope="${api_oidc_audience}"' in text
    assert 'deploy_smoke_scope="api://${deploy_smoke_scope}"' in text
    assert 'deploy_smoke_scope="${deploy_smoke_scope}/.default"' in text
    assert '--scope "${deploy_smoke_scope}" \\' in text
    assert 'Normalized quoted API_OIDC_AUDIENCE before deploy smoke token minting.' in text
    assert 'bootstrap_session_cookie() {' in text
    assert 'deploy_smoke_cookie_jar="$(bootstrap_session_cookie "${deploy_smoke_token}")"' in text
    assert 'expect_status 200 -b "${cookie_jar}" "https://${fqdn}/api/auth/session"' in text
    assert 'expect_status 307 -b "${deploy_smoke_cookie_jar}" "https://${fqdn}/docs"' in text
    assert 'expect_status 307 -b "${deploy_smoke_cookie_jar}" "https://${fqdn}/openapi.json"' in text
    assert '-b "${deploy_smoke_cookie_jar}" \\' in text
    assert 'extract_session_csrf_token() {' in text
    assert '-H "Origin: https://${fqdn}" \\' in text
    assert '-H "X-CSRF-Token: ${ai_csrf_token}" \\' in text
    assert 'if [ "${API_DEPLOY_MANIFEST}" = "deploy/app_api.yaml" ]; then' in text
    assert "az containerapp job start \\" in text
    assert "az containerapp job execution show \\" in text
    assert "az containerapp revision show \\" in text
    assert "az containerapp revision list \\" in text
    assert "properties.latestRevisionName" in text
    assert "properties.latestReadyRevisionName" in text
    assert 'verification_mode="internal-smoke-job"' in text
    assert 'test "${actual_image}" = "${{ steps.inputs.outputs.image_digest }}"' in text
    assert "- name: Apply OAuth callback app manifest" in text
    assert 'az containerapp update --name "${OAUTH_CALLBACK_APP_NAME}"' in text
    assert "echo \"actual_image=${actual_image}\"" in text
    assert "- name: Dispatch verified control-plane release to jobs" in text
    assert "control_plane_released" in text
    assert "Release SHA" in text
    assert "Selected image" in text
    assert "Deployed image" in text
    assert "guarded rollback" in text
    assert "/api/v1/openapi.json" not in text


def test_container_workflows_prevent_stale_build_inputs() -> None:
    workflow_dir = repo_root() / ".github" / "workflows"
    workflow_texts = "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(workflow_dir.glob("*.yml"))
    )
    dockerfile = (repo_root() / "Dockerfile.asset_allocation_api").read_text(encoding="utf-8")

    assert ":latest" not in workflow_texts
    assert "az acr repository show-manifests" not in workflow_texts
    assert "docker build --pull" in workflow_texts
    assert "python scripts/workflows/validate_pinned_image_digests.py" in workflow_texts
    assert "FROM python:3.14-slim-bookworm@sha256:" in dockerfile


def test_deploy_workflow_exports_subscription_id_for_manifest_rendering() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "AZURE_SUBSCRIPTION_ID: ${{ vars.AZURE_SUBSCRIPTION_ID }}" in text
    assert "ACR_LOGIN_SERVER: ${{ vars.ACR_LOGIN_SERVER }}" in text
    assert "CONTAINER_APPS_ENVIRONMENT_ID: ${{ steps.azure.outputs.environment_id }}" in text
    assert "ACR_PULL_IDENTITY_CLIENT_ID: ${{ steps.azure.outputs.identity_client_id }}" in text
    assert "API_RUNTIME_IDENTITY_NAME: ${{ vars.API_RUNTIME_IDENTITY_NAME || 'asset-allocation-api-runtime-mi' }}" in text
    assert "API_RUNTIME_IDENTITY_RESOURCE_ID: ${{ steps.azure.outputs.api_runtime_identity_id }}" in text
    assert "API_RUNTIME_IDENTITY_CLIENT_ID: ${{ steps.azure.outputs.api_runtime_identity_client_id }}" in text
    assert (
        "API_COOKIE_AUTH_BEARER_ALLOWED_CLIENT_IDS: ${{ vars.API_COOKIE_AUTH_BEARER_ALLOWED_CLIENT_IDS || steps.azure.outputs.identity_client_id }}"
        in text
    )
    assert "ACR_PULL_IDENTITY_RESOURCE_ID: ${{ steps.azure.outputs.identity_id }}" in text
    assert 'az containerapp identity assign \\' in text
    assert '--user-assigned "${ACR_PULL_IDENTITY_RESOURCE_ID}" \\' in text
    assert '--user-assigned "${API_RUNTIME_IDENTITY_RESOURCE_ID}" \\' in text


def test_deploy_workflow_includes_ai_relay_runtime_env_and_smoke_checks() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "DEPLOY_SMOKE_BEARER_TOKEN" not in text
    assert "AI_RELAY_ENABLED: ${{ vars.AI_RELAY_ENABLED || 'false' }}" in text
    assert "AI_RELAY_PROVIDER: ${{ vars.AI_RELAY_PROVIDER || 'openai' }}" in text
    assert "AI_RELAY_API_KEY: ${{ secrets.AI_RELAY_API_KEY }}" in text
    assert "AZURE_OPENAI_ACCOUNT_NAME: ${{ vars.AZURE_OPENAI_ACCOUNT_NAME || 'asset-allocation-openai' }}" in text
    assert "AZURE_OPENAI_ENDPOINT: ${{ vars.AZURE_OPENAI_ENDPOINT }}" in text
    assert "AZURE_OPENAI_TOKEN_SCOPE: ${{ vars.AZURE_OPENAI_TOKEN_SCOPE || 'https://ai.azure.com/.default' }}" in text
    assert "az cognitiveservices account show \\" in text
    assert '[ "${AI_RELAY_PROVIDER}" = "azure_openai" ]' in text
    assert 'ai_relay_smoke_token="${AI_RELAY_SMOKE_BEARER_TOKEN:-${deploy_smoke_token}}"' in text
    assert "/api/ai/chat/stream" in text
    assert "AI_RELAY_SMOKE_BEARER_TOKEN" in text
    assert "AI_RELAY_SMOKE_FORBIDDEN_BEARER_TOKEN" in text


def test_deploy_workflow_includes_alpaca_runtime_env_and_secrets() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "ALPACA_TIMEOUT_SECONDS: ${{ vars.ALPACA_TIMEOUT_SECONDS || '10' }}" in text
    assert "ALPACA_MAX_RETRIES: ${{ vars.ALPACA_MAX_RETRIES || '2' }}" in text
    assert "ALPACA_BACKOFF_BASE_SECONDS: ${{ vars.ALPACA_BACKOFF_BASE_SECONDS || '0.25' }}" in text
    assert "ALPACA_REQUIRED_ROLES: ${{ vars.ALPACA_REQUIRED_ROLES }}" in text
    assert "ALPACA_TRADING_REQUIRED_ROLES: ${{ vars.ALPACA_TRADING_REQUIRED_ROLES || 'AssetAllocation.Alpaca.Trade' }}" in text
    assert "ALPACA_PAPER_TRADING_BASE_URL: ${{ vars.ALPACA_PAPER_TRADING_BASE_URL || 'https://paper-api.alpaca.markets' }}" in text
    assert "ALPACA_LIVE_TRADING_BASE_URL: ${{ vars.ALPACA_LIVE_TRADING_BASE_URL || 'https://api.alpaca.markets' }}" in text
    assert "ALPACA_PAPER_API_KEY_ID: ${{ secrets.ALPACA_PAPER_API_KEY_ID }}" in text
    assert "ALPACA_PAPER_SECRET_KEY: ${{ secrets.ALPACA_PAPER_SECRET_KEY }}" in text
    assert "ALPACA_LIVE_API_KEY_ID: ${{ secrets.ALPACA_LIVE_API_KEY_ID }}" in text
    assert "ALPACA_LIVE_SECRET_KEY: ${{ secrets.ALPACA_LIVE_SECRET_KEY }}" in text


def test_deploy_workflow_includes_etrade_and_schwab_runtime_env_and_secrets() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "KALSHI_ENABLED: ${{ vars.KALSHI_ENABLED || 'false' }}" in text
    assert "KALSHI_TRADING_ENABLED: ${{ vars.KALSHI_TRADING_ENABLED || 'false' }}" in text
    assert "KALSHI_TIMEOUT_SECONDS: ${{ vars.KALSHI_TIMEOUT_SECONDS || '15' }}" in text
    assert "KALSHI_READ_RETRY_ATTEMPTS: ${{ vars.KALSHI_READ_RETRY_ATTEMPTS || '2' }}" in text
    assert (
        "KALSHI_READ_RETRY_BASE_DELAY_SECONDS: ${{ vars.KALSHI_READ_RETRY_BASE_DELAY_SECONDS || '1' }}" in text
    )
    assert "KALSHI_TRADING_REQUIRED_ROLES: ${{ vars.KALSHI_TRADING_REQUIRED_ROLES || 'AssetAllocation.Kalshi.Trade' }}" in text
    assert "KALSHI_DEMO_BASE_URL: ${{ vars.KALSHI_DEMO_BASE_URL || 'https://demo-api.kalshi.co/trade-api/v2' }}" in text
    assert "KALSHI_DEMO_API_KEY_ID: ${{ secrets.KALSHI_DEMO_API_KEY_ID }}" in text
    assert "KALSHI_DEMO_PRIVATE_KEY_PEM: ${{ secrets.KALSHI_DEMO_PRIVATE_KEY_PEM }}" in text
    assert "KALSHI_LIVE_BASE_URL: ${{ vars.KALSHI_LIVE_BASE_URL || 'https://api.elections.kalshi.com/trade-api/v2' }}" in text
    assert "KALSHI_LIVE_API_KEY_ID: ${{ secrets.KALSHI_LIVE_API_KEY_ID }}" in text
    assert "KALSHI_LIVE_PRIVATE_KEY_PEM: ${{ secrets.KALSHI_LIVE_PRIVATE_KEY_PEM }}" in text
    assert "ETRADE_ENABLED: ${{ vars.ETRADE_ENABLED || 'false' }}" in text
    assert "ETRADE_TRADING_ENABLED: ${{ vars.ETRADE_TRADING_ENABLED || 'false' }}" in text
    assert "ETRADE_TIMEOUT_SECONDS: ${{ vars.ETRADE_TIMEOUT_SECONDS || '15' }}" in text
    assert "ETRADE_TRADING_REQUIRED_ROLES: ${{ vars.ETRADE_TRADING_REQUIRED_ROLES || 'AssetAllocation.ETrade.Trade' }}" in text
    assert "ETRADE_SANDBOX_CONSUMER_KEY: ${{ secrets.ETRADE_SANDBOX_CONSUMER_KEY }}" in text
    assert "ETRADE_SANDBOX_CONSUMER_SECRET: ${{ secrets.ETRADE_SANDBOX_CONSUMER_SECRET }}" in text
    assert "ETRADE_LIVE_CONSUMER_KEY: ${{ secrets.ETRADE_LIVE_CONSUMER_KEY }}" in text
    assert "ETRADE_LIVE_CONSUMER_SECRET: ${{ secrets.ETRADE_LIVE_CONSUMER_SECRET }}" in text
    assert "SCHWAB_ENABLED: ${{ vars.SCHWAB_ENABLED || 'false' }}" in text
    assert "SCHWAB_TRADING_ENABLED: ${{ vars.SCHWAB_TRADING_ENABLED || 'false' }}" in text
    assert "SCHWAB_TIMEOUT_SECONDS: ${{ vars.SCHWAB_TIMEOUT_SECONDS || '30' }}" in text
    assert "SCHWAB_PENDING_AUTH_TTL_SECONDS: ${{ vars.SCHWAB_PENDING_AUTH_TTL_SECONDS || '600' }}" in text
    assert "SCHWAB_TRADING_REQUIRED_ROLES: ${{ vars.SCHWAB_TRADING_REQUIRED_ROLES || 'AssetAllocation.Schwab.Trade' }}" in text
    assert "SCHWAB_CLIENT_ID: ${{ secrets.SCHWAB_CLIENT_ID }}" in text
    assert "SCHWAB_CLIENT_SECRET: ${{ secrets.SCHWAB_CLIENT_SECRET }}" in text
    assert "GMAIL_FROM_ADDRESS: ${{ vars.GMAIL_FROM_ADDRESS }}" in text
    assert "SCHWAB_REAUTH_NOTIFY_TO: ${{ vars.SCHWAB_REAUTH_NOTIFY_TO }}" in text
    assert "GMAIL_APP_PASSWORD: ${{ secrets.GMAIL_APP_PASSWORD }}" in text
    assert "SCHWAB_ACCESS_TOKEN" not in text
    assert "SCHWAB_REFRESH_TOKEN" not in text


def test_deploy_workflow_exports_manifest_runtime_env_surface() -> None:
    text = (repo_root() / ".github" / "workflows" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "API_PUBLIC_BASE_URL: ${{ vars.API_PUBLIC_BASE_URL }}" in text
    assert "ETRADE_CALLBACK_URL: ${{ vars.ETRADE_CALLBACK_URL }}" in text
    assert "SCHWAB_APP_CALLBACK_URL: ${{ vars.SCHWAB_APP_CALLBACK_URL }}" in text
    assert "SCHWAB_PENDING_AUTH_TTL_SECONDS: ${{ vars.SCHWAB_PENDING_AUTH_TTL_SECONDS || '600' }}" in text
    assert "UI_AUTH_PROVIDER: ${{ vars.UI_AUTH_PROVIDER || 'oidc' }}" in text
    assert "UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED: ${{ vars.UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED || 'false' }}" in text
    assert "UI_BREAK_GLASS_PASSWORD_ROLES: ${{ vars.UI_BREAK_GLASS_PASSWORD_ROLES }}" in text
    assert "UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS: ${{ vars.UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS }}" in text
    assert "UI_BREAK_GLASS_PASSWORD_EXPIRES_AT: ${{ vars.UI_BREAK_GLASS_PASSWORD_EXPIRES_AT }}" in text
    assert "UI_SHARED_PASSWORD_HASH: ${{ secrets.UI_SHARED_PASSWORD_HASH }}" in text
    assert "SYMBOL_ENRICHMENT_ENABLED: ${{ vars.SYMBOL_ENRICHMENT_ENABLED || 'false' }}" in text
    assert "SYMBOL_ENRICHMENT_MODEL: ${{ vars.SYMBOL_ENRICHMENT_MODEL }}" in text
    assert "SYMBOL_ENRICHMENT_CONFIDENCE_MIN: ${{ vars.SYMBOL_ENRICHMENT_CONFIDENCE_MIN }}" in text
    assert "SYMBOL_ENRICHMENT_MAX_SYMBOLS_PER_RUN: ${{ vars.SYMBOL_ENRICHMENT_MAX_SYMBOLS_PER_RUN }}" in text
    assert "SYMBOL_ENRICHMENT_ALLOWED_JOBS: ${{ vars.SYMBOL_ENRICHMENT_ALLOWED_JOBS }}" in text


def test_release_workflow_smoke_tests_built_image_before_push() -> None:
    text = (repo_root() / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "DOCKER_BUILDKIT=1 docker build" in text
    assert "--pull" in text
    assert "--no-cache" in text
    assert 'python -c "import api.service.app; import kalshi; import quiver_provider; import schwab"' in text
    assert text.index('python -c "import api.service.app; import kalshi; import quiver_provider; import schwab"') < text.index(
        'docker push "${image_ref}"'
    )


def test_api_dockerfile_copies_all_packaged_roots() -> None:
    root = repo_root()
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    package_patterns = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    package_roots = sorted({pattern.removesuffix("*") for pattern in package_patterns if pattern.endswith("*")})
    dockerfile = (root / "Dockerfile.asset_allocation_api").read_text(encoding="utf-8")

    missing = [
        package_root
        for package_root in package_roots
        if f"COPY asset-allocation-control-plane/{package_root}/ {package_root}/" not in dockerfile
    ]

    assert missing == []
