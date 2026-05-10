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
    assert "python -m pip install --no-deps -r" in install_script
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

    assert "export API_AUTH_SESSION_MODE=bearer" in release
    assert "export UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED=false" in release
    assert "unset UI_AUTH_PROVIDER" in release
    assert "unset API_OIDC_ISSUER" in release
    assert "unset UI_OIDC_CLIENT_ID" in release
    assert "unset UI_SHARED_PASSWORD_HASH" in release
    assert 'API_OIDC_ISSUER: ""' in release
    assert 'UI_AUTH_PROVIDER: ""' in release
    assert 'UI_OIDC_CLIENT_ID: ""' in release
    assert 'UI_SHARED_PASSWORD_HASH: ""' in release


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
    assert '--secret "id=pipconfig,src=${pip_config_path}"' in build_script
    assert 'DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-1}" docker build' in build_script


def test_azure_release_reuses_ci_install_and_docker_build_helpers() -> None:
    release = read("azure-pipelines/release.yml")

    assert "bash scripts/azure-devops/install-control-plane-python.sh" in release
    assert "bash scripts/azure-devops/build-control-plane-api-image.sh" in release
    assert "python -m pip install -e ." not in release
    assert "emit-shared-versions" in release
    assert 'CONTRACTS_VERSION="${contracts_version}"' in release
    assert 'RUNTIME_COMMON_VERSION="${runtime_common_version}"' in release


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
    assert 'export UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED="${UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED:-false}"' in deploy
    assert "Control-plane UI auth pre-render:" in deploy
    assert "ADO auth drift: UI_AUTH_PROVIDER=password but UI_SHARED_PASSWORD_HASH is not selected" in deploy
    assert 'export UI_SHARED_PASSWORD_HASH=""' in deploy


def test_azure_security_pins_and_verifies_pip_audit_like_github() -> None:
    security = read("azure-pipelines/security.yml")
    github_security = read(".github/workflows/security.yml")

    assert 'PIP_AUDIT_VERSION="2.10.0"' in security
    assert 'PIP_AUDIT_WHEEL="pip_audit-${PIP_AUDIT_VERSION}-py3-none-any.whl"' in security
    assert "16e02093872fac97580303f0848fa3ad64f7ecf600736ea7835a2b24de49613f" in security
    assert "sha256sum -c -" in security
    assert 'python -m pip download --only-binary=:all: --no-deps "pip-audit==${PIP_AUDIT_VERSION}"' in security
    assert 'python -m pip install ".pip-audit-wheel/${PIP_AUDIT_WHEEL}"' in security

    assert "artifacts/pip-audit-runtime.json" in security
    assert "artifacts/pip-audit-dev.json" in security
    assert "python -m pip_audit --strict --disable-pip --no-deps -r requirements.lock.txt" in security
    assert (
        "python -m pip_audit --strict --disable-pip --no-deps "
        "--ignore-vuln GHSA-5239-wwwm-4pmq -r requirements-dev.lock.txt"
    ) in security
    assert "pip-audit --strict --ignore-vuln GHSA-5239-wwwm-4pmq -r requirements-dev.lock.txt" in github_security
