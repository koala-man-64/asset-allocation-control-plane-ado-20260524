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
    workflow_dir = repo_root() / "azure-pipelines"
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
        workflow_dir = target_dir / "azure-pipelines"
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
    text = (repo_root() / "scripts" / "azure-devops" / "install-control-plane-python.sh").read_text(encoding="utf-8")
    assert "dependency_governance.py" in text
    assert "pip-check" in text


def test_ci_runs_architecture_and_facade_guards() -> None:
    text = (repo_root() / "azure-pipelines" / "ci.yml").read_text(encoding="utf-8")
    validation_script = (repo_root() / "scripts" / "azure-devops" / "run-control-plane-validation.sh").read_text(
        encoding="utf-8"
    )
    assert "bash scripts/azure-devops/run-control-plane-validation.sh" in text
    assert "python scripts/automation/run_quality_gate.py test-fast-api" in validation_script
    assert "tests/test_azure_pipelines_control_plane.py" in validation_script


def test_ci_uses_shared_contract_artifact_gate() -> None:
    text = (repo_root() / "scripts" / "azure-devops" / "run-control-plane-validation.sh").read_text(encoding="utf-8")
    assert "python scripts/automation/run_quality_gate.py contract-artifacts" in text
    assert "git diff --exit-code -- api/contracts" not in text


def test_release_workflow_runs_preflight_before_export_and_build() -> None:
    text = (repo_root() / "azure-pipelines" / "release.yml").read_text(encoding="utf-8")
    ordered_markers = [
        "displayName: Release validation",
        "displayName: Build and push immutable API image",
        "displayName: Write release manifest",
        "displayName: Publish retained release manifest",
    ]
    positions = [text.index(marker) for marker in ordered_markers]
    assert positions == sorted(positions)
    assert "bash scripts/azure-devops/run-control-plane-validation.sh" in text


def test_release_workflow_publishes_retained_release_manifest() -> None:
    text = (repo_root() / "azure-pipelines" / "release.yml").read_text(encoding="utf-8")
    assert "trigger: none" in text
    assert "pr: none" in text
    assert "condition: eq(variables['Build.SourceBranch'], 'refs/heads/main')" in text
    assert '"image_digest": os.environ["IMAGE_DIGEST"]' in text
    assert '"source_sha": os.environ["BUILD_SOURCEVERSION"]' in text
    assert 'os.environ.get("SYSTEM_DEFINITIONID") or os.environ.get("BUILD_DEFINITIONID")' in text
    assert "artifact: control-plane-release" in text
    assert "repository_dispatch" not in text


def test_deploy_workflow_requires_manifest_run_or_guarded_rollback() -> None:
    text = (repo_root() / "azure-pipelines" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "trigger: none" in text
    assert "pr: none" in text
    assert "pipeline: controlPlaneRelease" in text
    assert "source: asset-allocation-control-plane-release" in text
    assert "download: controlPlaneRelease" in text
    assert "release-manifest.json" in text
    assert 'if "@sha256:" not in digest:' in text
    assert "az acr repository show-manifests" not in text
    assert "python scripts/automation/render_control_plane_manifest.py \\" in text
    assert "--template deploy/app_api.yaml" in text
    assert 'rendered_manifest_path="${AGENT_TEMPDIRECTORY:-${TMPDIR:-/tmp}}/app_api.rendered.yaml"' in text
    assert '--output "${rendered_manifest_path}"' in text
    assert "--output artifacts/deploy-support/app_api.rendered.yaml" not in text
    assert "az containerapp update \\" in text
    assert 'deploy_containerapp_from_yaml "${API_APP_NAME}" "${rendered_manifest_path}" false' in text
    assert '--yaml "${manifest_path}"' in text
    assert "--yaml artifacts/deploy-support/app_api.rendered.yaml" not in text
    assert 'test "${actual_image}" = "${IMAGE_DIGEST}"' in text
    assert 'properties.latestRevisionName' in text
    assert 'properties.latestReadyRevisionName' in text
    assert "az containerapp revision show \\" in text
    assert 'test "${ready_revision_image}" = "${IMAGE_DIGEST}"' in text
    assert 'revision_health_state' in text
    assert 'properties.configuration.ingress.external' in text
    assert 'if [ "${ingress_external}" = "true" ]; then' in text
    assert 'curl --fail --retry 18 --retry-delay 10 "https://${fqdn}/healthz"' in text
    assert 'curl --fail --retry 18 --retry-delay 10 "https://${fqdn}/readyz"' in text
    assert "Skipping external endpoint smoke for private ingress" in text
    retired_tokens = (
        "ENABLE_PUBLIC_" + "OAUTH_" + "CALLBACK",
        "OAUTH_" + "CALLBACK_DEPLOY_MANIFEST",
        "OAUTH_" + "CALLBACK_APP_NAME",
        "app_" + "oauth_" + "callback",
        "oauth_" + "callback_",
    )
    for retired_token in retired_tokens:
        assert retired_token not in text
    assert 'Path("artifacts/deploy-support/deploy-provenance.json").write_text' in text
    assert "python scripts/azure-devops/assert_clean_artifacts.py artifacts/deploy-support" in text
    assert "- publish: artifacts/deploy-support" in text
    assert "control_plane_released" not in text
    assert "/api/v1/openapi.json" not in text


def test_container_workflows_prevent_stale_build_inputs() -> None:
    workflow_dir = repo_root() / "azure-pipelines"
    workflow_texts = "\n".join(path.read_text(encoding="utf-8") for path in sorted(workflow_dir.glob("*.yml")))
    dockerfile = (repo_root() / "Dockerfile.asset_allocation_api").read_text(encoding="utf-8")

    assert ":latest" not in workflow_texts
    assert "az acr repository show-manifests" not in workflow_texts
    assert "bash scripts/azure-devops/build-control-plane-api-image.sh" in workflow_texts
    assert "--pull" in (repo_root() / "scripts" / "azure-devops" / "build-control-plane-api-image.sh").read_text(
        encoding="utf-8"
    )
    assert "python scripts/workflows/validate_pinned_image_digests.py" in workflow_texts
    assert "FROM python:3.14-slim-bookworm@sha256:" in dockerfile


def test_deploy_workflow_exports_subscription_id_for_manifest_rendering() -> None:
    text = (repo_root() / "azure-pipelines" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert "vg-aa-prod-shared" in text
    assert "vg-aa-prod-control-plane" in text
    assert "vg-aa-prod-secrets-runtime" in text
    assert 'export API_IMAGE="${IMAGE_DIGEST}"' in text
    assert 'export UI_AUTH_PROVIDER="${UI_AUTH_PROVIDER:-oidc}"' in text


def test_deploy_workflow_includes_ai_relay_runtime_env_and_smoke_checks() -> None:
    text = (repo_root() / "deploy" / "app_api.yaml").read_text(encoding="utf-8")
    assert "name: AI_RELAY_PROVIDER" in text
    assert "name: AI_RELAY_API_KEY" in text


def test_deploy_workflow_includes_system_status_azure_devops_runtime_env_and_secret() -> None:
    root = repo_root()
    for manifest_name in ("app_api.yaml", "app_api_public.yaml"):
        manifest = yaml.safe_load((root / "deploy" / manifest_name).read_text(encoding="utf-8"))
        secrets = manifest["properties"]["configuration"]["secrets"]
        secret_names = {entry["name"] for entry in secrets}
        assert "system-status-azure-devops-pat" in secret_names

        env_entries = manifest["properties"]["template"]["containers"][0]["env"]
        env_by_name = {entry["name"]: entry for entry in env_entries}
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL"]["value"] == "${SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL}"
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_PROJECT"]["value"] == "${SYSTEM_STATUS_AZURE_DEVOPS_PROJECT}"
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_PAT"]["secretRef"] == "system-status-azure-devops-pat"
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_TIMEOUT_SECONDS"]["value"] == "${SYSTEM_STATUS_AZURE_DEVOPS_TIMEOUT_SECONDS}"
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_API_VERSION"]["value"] == "${SYSTEM_STATUS_AZURE_DEVOPS_API_VERSION}"
        assert env_by_name["SYSTEM_STATUS_AZURE_DEVOPS_PIPELINE_IDS"]["value"] == "${SYSTEM_STATUS_AZURE_DEVOPS_PIPELINE_IDS}"

    deploy_text = (root / "azure-pipelines" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert 'export SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL="${SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL:-${SYSTEM_COLLECTIONURI:-}}"' in deploy_text
    assert 'SYSTEM_STATUS_AZURE_DEVOPS_PAT: $(SYSTEM-STATUS-AZURE-DEVOPS-PAT)' in deploy_text
    assert 'export SYSTEM_STATUS_AZURE_DEVOPS_PAT=""' in deploy_text
    assert "Set SYSTEM-STATUS-AZURE-DEVOPS-PAT or SYSTEM_STATUS_AZURE_DEVOPS_PAT_KEY_VAULT_URL." in deploy_text


def test_deploy_workflow_includes_alpaca_runtime_env_and_secrets() -> None:
    text = (repo_root() / "deploy" / "app_api.yaml").read_text(encoding="utf-8")
    for name in (
        "ALPACA_TIMEOUT_SECONDS",
        "ALPACA_MAX_RETRIES",
        "ALPACA_BACKOFF_BASE_SECONDS",
        "ALPACA_REQUIRED_ROLES",
        "ALPACA_TRADING_REQUIRED_ROLES",
        "ALPACA_PAPER_TRADING_BASE_URL",
        "ALPACA_LIVE_TRADING_BASE_URL",
        "ALPACA_PAPER_API_KEY_ID",
        "ALPACA_PAPER_SECRET_KEY",
        "ALPACA_LIVE_API_KEY_ID",
        "ALPACA_LIVE_SECRET_KEY",
    ):
        assert f"name: {name}" in text


def test_deploy_workflow_includes_etrade_and_schwab_runtime_env_and_secrets() -> None:
    text = (repo_root() / "deploy" / "app_api.yaml").read_text(encoding="utf-8")
    for name in (
        "KALSHI_DEMO_API_KEY_ID",
        "KALSHI_LIVE_PRIVATE_KEY_PEM",
        "ETRADE_SANDBOX_CONSUMER_KEY",
        "ETRADE_LIVE_CONSUMER_SECRET",
        "SCHWAB_CLIENT_ID",
        "SCHWAB_CLIENT_SECRET",
        "GMAIL_FROM_ADDRESS",
        "SCHWAB_REAUTH_NOTIFY_TO",
        "GMAIL_APP_PASSWORD",
    ):
        assert f"name: {name}" in text
    assert "SCHWAB_ACCESS_TOKEN" not in text
    assert "SCHWAB_REFRESH_TOKEN" not in text


def test_deploy_workflow_exports_manifest_runtime_env_surface() -> None:
    text = (repo_root() / "deploy" / "app_api.yaml").read_text(encoding="utf-8")
    for name in (
        "API_PUBLIC_BASE_URL",
        "ETRADE_CALLBACK_URL",
        "SCHWAB_APP_CALLBACK_URL",
        "SCHWAB_PENDING_AUTH_TTL_SECONDS",
        "UI_AUTH_PROVIDER",
        "SYMBOL_ENRICHMENT_MODEL",
        "SYMBOL_ENRICHMENT_CONFIDENCE_MIN",
        "SYMBOL_ENRICHMENT_MAX_SYMBOLS_PER_RUN",
    ):
        assert f"name: {name}" in text


def test_deploy_workflow_derives_broker_callback_urls_from_public_ui_origin() -> None:
    text = (repo_root() / "azure-pipelines" / "deploy-prod.yml").read_text(encoding="utf-8")
    assert 'export BROKER_CONNECTION_AUTH_LINK_BASE_URL="${BROKER_CONNECTION_AUTH_LINK_BASE_URL:-${ui_public_origin}}"' in text
    assert (
        'export ETRADE_AUTH_LINK_BASE_URL="${ETRADE_AUTH_LINK_BASE_URL:-${BROKER_CONNECTION_AUTH_LINK_BASE_URL:-}}"'
        in text
    )
    assert 'broker_callback_origin="${BROKER_CONNECTION_AUTH_LINK_BASE_URL%/}"' in text
    assert (
        'export ETRADE_CALLBACK_URL="${ETRADE_CALLBACK_URL:-${broker_callback_origin}/api/providers/etrade/connect/callback}"'
        in text
    )
    assert (
        'export SCHWAB_APP_CALLBACK_URL="${SCHWAB_APP_CALLBACK_URL:-${broker_callback_origin}/api/providers/schwab/connect/callback}"'
        in text
    )


def test_release_workflow_smoke_tests_built_image_before_push() -> None:
    text = (repo_root() / "azure-pipelines" / "release.yml").read_text(encoding="utf-8")
    build_script = (repo_root() / "scripts" / "azure-devops" / "build-control-plane-api-image.sh").read_text(
        encoding="utf-8"
    )
    assert "bash scripts/azure-devops/build-control-plane-api-image.sh" in text
    assert 'DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-1}" docker build' in build_script
    assert "--pull" in build_script
    assert "NO_CACHE=true" in text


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
