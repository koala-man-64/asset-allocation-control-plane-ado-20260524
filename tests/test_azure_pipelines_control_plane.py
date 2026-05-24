from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_azure_ci_installs_first_party_shared_packages_without_dependency_resolution() -> None:
    ci = read("azure-pipelines/ci.yml")
    install_script = read("scripts/azure-devops/install-control-plane-python.sh")

    assert "bash scripts/azure-devops/install-control-plane-python.sh" in ci
    assert "RUN_PIP_CHECK=true" in ci
    assert "python -m pip install -e ." not in ci
    assert "check-shared-compat" in install_script
    assert "--allow-newer-contracts" in install_script
    assert "python -m pip install --force-reinstall --no-cache-dir --no-deps -r" in install_script
    assert 'python -m pip install -e "${repo_path}" --no-deps' in install_script
    assert "pip-check" in install_script


def test_azure_ci_and_release_run_tests_in_local_test_mode() -> None:
    ci = read("azure-pipelines/ci.yml")
    release = read("azure-pipelines/release.yml")

    for text in (ci, release):
        assert 'TEST_MODE: "1"' in text
        assert "AZURE_STORAGE_CONNECTION_STRING: DefaultEndpointsProtocol=https;AccountName=test;" in text
        assert "POSTGRES_DSN: postgresql://user:pass@localhost:5432/asset_allocation?sslmode=disable" in text
        assert "ALPHA_VANTAGE_API_KEY: test" in text
        assert "MASSIVE_API_KEY: test" in text
        assert "AI_RELAY_API_KEY: test" in text

    assert "export API_AUTH_SESSION_MODE=bearer" in release
    assert "unset UI_AUTH_PROVIDER" in release
    assert "unset API_OIDC_ISSUER" in release
    assert "unset UI_OIDC_CLIENT_ID" in release
    assert 'API_OIDC_ISSUER: ""' in release
    assert 'UI_AUTH_PROVIDER: ""' in release
    assert 'UI_OIDC_CLIENT_ID: ""' in release


def test_azure_ci_and_release_use_bounded_control_plane_validation() -> None:
    ci = read("azure-pipelines/ci.yml")
    release = read("azure-pipelines/release.yml")
    validation_script = read("scripts/azure-devops/run-control-plane-validation.sh")

    assert "bash scripts/azure-devops/run-control-plane-validation.sh" in ci
    assert "bash scripts/azure-devops/run-control-plane-validation.sh" in release
    assert "python -m pytest -q" not in ci
    assert "python -m pytest -q" not in release
    assert "python scripts/automation/run_quality_gate.py lint-python" in validation_script
    assert "python scripts/automation/run_quality_gate.py test-fast-api" in validation_script
    assert "python scripts/automation/run_quality_gate.py contract-artifacts" in validation_script
    assert "tests/test_azure_devops_finalize_cutover.py" in validation_script
    assert "tests/test_azure_pipelines_control_plane.py" in validation_script
    assert "python -m build --wheel --sdist" in validation_script


def test_azure_ci_builds_api_image_from_expected_parent_context_with_feed_auth() -> None:
    ci = read("azure-pipelines/ci.yml")
    build_script = read("scripts/azure-devops/build-control-plane-api-image.sh")

    assert "displayName: Docker API image build" in ci
    assert "PipAuthenticate@1" in ci
    assert "bash scripts/azure-devops/build-control-plane-api-image.sh" in ci
    assert "docker build --pull --file Dockerfile.asset_allocation_api" not in ci
    assert 'repo_context_name="${REPO_CONTEXT_NAME:-asset-allocation-control-plane}"' in build_script
    assert "emit-shared-versions" in build_script
    assert 'contracts_version="${CONTRACTS_VERSION:-${contracts_version:-}}"' in build_script
    assert 'runtime_common_version="${RUNTIME_COMMON_VERSION:-${runtime_common_version:-}}"' in build_script
    assert 'build_args+=(--build-arg "CONTRACTS_VERSION=${contracts_version}")' in build_script
    assert 'build_args+=(--build-arg "RUNTIME_COMMON_VERSION=${runtime_common_version}")' in build_script
    assert '--secret "id=pipconfig,src=${pip_config_path}"' in build_script
    assert 'DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-1}" docker build' in build_script


def test_azure_release_reuses_ci_install_and_docker_build_helpers() -> None:
    release = read("azure-pipelines/release.yml")

    assert "bash scripts/azure-devops/install-control-plane-python.sh" in release
    assert "bash scripts/azure-devops/build-control-plane-api-image.sh" in release
    assert "python -m pip install -e ." not in release
    assert "emit-shared-versions" in release
    assert "scripts/workflows/resolve_shared_versions.py" in release
    assert 'CONTRACTS_VERSION="${CONTRACTS_VERSION}"' in release
    assert 'RUNTIME_COMMON_VERSION="${RUNTIME_COMMON_VERSION}"' in release


def test_azure_deploy_prod_installs_manifest_renderer_dependencies() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    install_step = "Install deployment manifest renderer dependencies"
    render_script = "python scripts/automation/render_control_plane_manifest.py"

    assert install_step in deploy
    assert "python -m pip install PyYAML==6.0.3" in deploy
    assert deploy.index(install_step) < deploy.index(render_script)


def test_azure_deploy_reports_ui_auth_drift_before_manifest_rendering() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert 'export UI_AUTH_PROVIDER="${UI_AUTH_PROVIDER:-oidc}"' in deploy
    assert 'export API_AUTH_SESSION_MODE="${API_AUTH_SESSION_MODE:-bearer}"' in deploy
    assert "Control-plane UI auth pre-render:" in deploy
    assert "Unsupported UI_AUTH_PROVIDER=${UI_AUTH_PROVIDER}. Expected oidc." in deploy
    assert "Unsupported API_AUTH_SESSION_MODE=${API_AUTH_SESSION_MODE}. Expected bearer." in deploy


def test_azure_deploy_resolves_manifest_resource_ids_before_rendering() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert ': "${ACR_PULL_IDENTITY_NAME:?Set ACR_PULL_IDENTITY_NAME.}"' in deploy
    assert ': "${API_RUNTIME_IDENTITY_NAME:?Set API_RUNTIME_IDENTITY_NAME.}"' in deploy
    assert ': "${CONTAINER_APPS_ENVIRONMENT_NAME:?Set CONTAINER_APPS_ENVIRONMENT_NAME.}"' in deploy
    assert 'az identity show --name "${ACR_PULL_IDENTITY_NAME}"' in deploy
    assert 'az identity show --name "${API_RUNTIME_IDENTITY_NAME}"' in deploy
    assert 'az containerapp env show --name "${CONTAINER_APPS_ENVIRONMENT_NAME}"' in deploy
    assert 'export ACR_PULL_IDENTITY_RESOURCE_ID="${acr_pull_identity_id}"' in deploy
    assert 'export API_RUNTIME_IDENTITY_RESOURCE_ID="${api_runtime_identity_id}"' in deploy
    assert 'export API_RUNTIME_IDENTITY_CLIENT_ID="${api_runtime_identity_client_id}"' in deploy
    assert 'export CONTAINER_APPS_ENVIRONMENT_ID="${container_apps_environment_id}"' in deploy
    assert deploy.index("export CONTAINER_APPS_ENVIRONMENT_ID") < deploy.index(
        "python scripts/automation/render_control_plane_manifest.py"
    )


def test_azure_deploy_maps_runtime_secret_variables_for_manifest_rendering() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    for mapping in (
        "AZURE_STORAGE_CONNECTION_STRING: $(AZURE-STORAGE-CONNECTION-STRING)",
        "POSTGRES_DSN: $(POSTGRES-DSN)",
        "ALPHA_VANTAGE_API_KEY: $(ALPHA-VANTAGE-API-KEY)",
        "MASSIVE_API_KEY: $(MASSIVE-API-KEY)",
        "QUIVER_API_KEY: $(QUIVER-API-KEY)",
        "ALPACA_PAPER_API_KEY_ID: $(ALPACA-PAPER-API-KEY-ID)",
        "ALPACA_LIVE_SECRET_KEY: $(ALPACA-LIVE-SECRET-KEY)",
        "ETRADE_SANDBOX_CONSUMER_KEY: $(ETRADE-SANDBOX-CONSUMER-KEY)",
        "ETRADE_LIVE_CONSUMER_SECRET: $(ETRADE-LIVE-CONSUMER-SECRET)",
        "SCHWAB_CLIENT_ID: $(SCHWAB-CLIENT-ID)",
        "SCHWAB_CLIENT_SECRET: $(SCHWAB-CLIENT-SECRET)",
        "GMAIL_APP_PASSWORD: $(GMAIL-APP-PASSWORD)",
        "AI_RELAY_API_KEY: $(AI-RELAY-API-KEY)",
    ):
        assert mapping in deploy


def test_azure_deploy_sets_optional_manifest_defaults() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    for expected in (
        'export API_OIDC_JWKS_URL="${API_OIDC_JWKS_URL:-}"',
        'export API_OIDC_REQUIRED_SCOPES="${API_OIDC_REQUIRED_SCOPES:-}"',
        'export ALPACA_REQUIRED_ROLES="${ALPACA_REQUIRED_ROLES:-}"',
        'export ETRADE_TOKEN_STORE_CONTAINER="${ETRADE_TOKEN_STORE_CONTAINER:-etrade-oauth}"',
        'export ETRADE_TOKEN_STORE_BLOB_NAME="${ETRADE_TOKEN_STORE_BLOB_NAME:-tokens.json}"',
        'export ETRADE_REQUIRED_ROLES="${ETRADE_REQUIRED_ROLES:-}"',
        'export ETRADE_AUTH_LINK_BASE_URL="${ETRADE_AUTH_LINK_BASE_URL:-${BROKER_CONNECTION_AUTH_LINK_BASE_URL:-}}"',
        'export ETRADE_AUTH_NOTIFY_TO="${ETRADE_AUTH_NOTIFY_TO:-${SCHWAB_REAUTH_NOTIFY_TO:-}}"',
        'export SCHWAB_PENDING_AUTH_TTL_SECONDS="${SCHWAB_PENDING_AUTH_TTL_SECONDS:-600}"',
        'export SCHWAB_REQUIRED_ROLES="${SCHWAB_REQUIRED_ROLES:-}"',
        'export SCHWAB_TOKEN_STORE_CONTAINER="${SCHWAB_TOKEN_STORE_CONTAINER:-schwab-oauth}"',
        'export SCHWAB_TOKEN_STORE_BLOB_NAME="${SCHWAB_TOKEN_STORE_BLOB_NAME:-tokens.json}"',
        'export SCHWAB_REAUTH_NOTIFY_TO="${SCHWAB_REAUTH_NOTIFY_TO:-rdprokes@gmail.com}"',
        'export GMAIL_FROM_ADDRESS="${GMAIL_FROM_ADDRESS:-rdprokes@gmail.com}"',
        'export KALSHI_REQUIRED_ROLES="${KALSHI_REQUIRED_ROLES:-}"',
        'export KALSHI_DEMO_BASE_URL="${KALSHI_DEMO_BASE_URL:-https://external-api.demo.kalshi.co/trade-api/v2}"',
        'export KALSHI_LIVE_BASE_URL="${KALSHI_LIVE_BASE_URL:-https://external-api.kalshi.com/trade-api/v2}"',
        'export KALSHI_DEMO_API_KEY_ID="${KALSHI_DEMO_API_KEY_ID:-}"',
        'export KALSHI_DEMO_PRIVATE_KEY_PEM="${KALSHI_DEMO_PRIVATE_KEY_PEM:-}"',
        'export UI_OIDC_POST_LOGOUT_REDIRECT_URI="${UI_OIDC_POST_LOGOUT_REDIRECT_URI:-}"',
        'export SYSTEM_HEALTH_RESOURCE_HEALTH_API_VERSION="${SYSTEM_HEALTH_RESOURCE_HEALTH_API_VERSION:-2022-10-01}"',
        'export SYSTEM_HEALTH_MONITOR_METRICS_API_VERSION="${SYSTEM_HEALTH_MONITOR_METRICS_API_VERSION:-2018-01-01}"',
        'export SYSTEM_HEALTH_MONITOR_METRICS_CONTAINERAPP_METRICS="${SYSTEM_HEALTH_MONITOR_METRICS_CONTAINERAPP_METRICS:-}"',
        'export SYSTEM_HEALTH_MONITOR_METRICS_JOB_METRICS="${SYSTEM_HEALTH_MONITOR_METRICS_JOB_METRICS:-}"',
    ):
        assert expected in deploy


def test_azure_deploy_does_not_apply_public_oauth_callback_manifest() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert "deploy_containerapp_from_yaml()" in deploy
    assert 'deploy_containerapp_from_yaml "${API_APP_NAME}" "${rendered_manifest_path}" false' in deploy
    retired_tokens = (
        "ENABLE_PUBLIC_" + "OAUTH_" + "CALLBACK",
        "OAUTH_" + "CALLBACK_APP_NAME",
        "OAUTH_" + "CALLBACK_DEPLOY_MANIFEST",
        "app_" + "oauth_" + "callback",
        "oauth_" + "callback_",
        '"oauth_' + 'callback_enabled"',
    )
    for retired_token in retired_tokens:
        assert retired_token not in deploy


def test_azure_deploy_applies_broker_connection_maintainer_scheduled_job_manifest() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert "BROKER_CONNECTION_MAINTAINER_APP_NAME" not in deploy
    assert "deploy/app_broker_connection_maintainer.yaml" not in deploy
    assert "app_broker_connection_maintainer.rendered.yaml" not in deploy
    assert 'export BROKER_CONNECTION_MAINTAINER_JOB_NAME="${BROKER_CONNECTION_MAINTAINER_JOB_NAME:-asset-allocation-broker-connection-maintainer}"' in deploy
    assert 'export BROKER_CONNECTION_MAINTAINER_CRON_EXPRESSION="${BROKER_CONNECTION_MAINTAINER_CRON_EXPRESSION:-0 10 * * *}"' in deploy
    assert 'export BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS="${BROKER_CONNECTION_MAINTAINER_REFRESH_WINDOW_SECONDS:-86400}"' in deploy
    assert "deploy_containerapp_job_from_yaml()" in deploy
    assert "az containerapp job create \\" in deploy
    assert "az containerapp job update \\" in deploy
    assert "az containerapp show --name \"${job_name}\"" in deploy
    assert "Legacy Container App ${job_name} still exists" in deploy
    assert "--template deploy/job_broker_connection_maintainer.yaml" in deploy
    assert 'deploy_containerapp_job_from_yaml "${BROKER_CONNECTION_MAINTAINER_JOB_NAME}" "${broker_maintainer_manifest_path}"' in deploy
    assert 'test "${broker_maintainer_trigger_type}" = "Schedule"' in deploy
    assert 'test "${broker_maintainer_cron}" = "${BROKER_CONNECTION_MAINTAINER_CRON_EXPRESSION}"' in deploy
    assert "contains(properties.template.containers[0].command, '--once')" in deploy


def test_azure_deploy_stamps_container_app_release_provenance_tags() -> None:
    deploy = read("azure-pipelines/deploy-prod.yml")

    assert 'release_pipeline_name="${RESOURCES_PIPELINE_CONTROLPLANERELEASE_DEFINITIONNAME:-asset-allocation-control-plane-release}"' in deploy
    assert 'provenance_tags=(' in deploy
    assert '"aa_repo=asset-allocation-control-plane"' in deploy
    assert '"aa_source_sha=${RELEASE_SOURCE_SHA}"' in deploy
    assert '"aa_image_digest=${IMAGE_DIGEST}"' in deploy
    assert '"aa_contracts_version=${CONTRACTS_VERSION}"' in deploy
    assert '"aa_runtime_common_version=${RUNTIME_COMMON_VERSION}"' in deploy
    assert '"aa_package_version=${PACKAGE_VERSION}"' in deploy
    assert "az tag update \\" in deploy
    assert "--operation Merge \\" in deploy
    assert 'apply_containerapp_provenance_tags "${API_APP_NAME}"' in deploy
    assert '"contracts_version": os.environ["CONTRACTS_VERSION"]' in deploy
    assert '"runtime_common_version": os.environ["RUNTIME_COMMON_VERSION"]' in deploy
    assert '"package_version": os.environ["PACKAGE_VERSION"]' in deploy
    assert '"release_run_id": os.environ["DEPLOY_RELEASE_RUN_ID"]' in deploy
    assert '"deploy_run_id": os.environ["DEPLOY_DEPLOY_RUN_ID"]' in deploy


def test_azure_security_pins_and_verifies_pip_audit() -> None:
    security = read("azure-pipelines/security.yml")

    assert 'PIP_AUDIT_VERSION="2.10.0"' in security
    assert 'PIP_AUDIT_WHEEL="pip_audit-${PIP_AUDIT_VERSION}-py3-none-any.whl"' in security
    assert "16e02093872fac97580303f0848fa3ad64f7ecf600736ea7835a2b24de49613f" in security
    assert "sha256sum -c -" in security
    assert 'python -m pip download --only-binary=:all: --no-deps "pip-audit==${PIP_AUDIT_VERSION}"' in security
    assert 'python -m pip install ".pip-audit-wheel/${PIP_AUDIT_WHEEL}"' in security

    assert "artifacts/pip-audit-runtime.json" in security
    assert "artifacts/pip-audit-dev.json" in security
    assert "PYSEC-2025-183 / CVE-2025-45768 is disputed" in security
    assert "Control-plane verifies Microsoft OIDC bearer tokens with RS256 JWKS keys only." in security
    assert (
        "python -m pip_audit --strict --disable-pip --no-deps "
        "--ignore-vuln PYSEC-2025-183 -r requirements.lock.txt"
    ) in security
    assert (
        "python -m pip_audit --strict --disable-pip --no-deps "
        "--ignore-vuln GHSA-5239-wwwm-4pmq -r requirements-dev.lock.txt"
    ) in security
