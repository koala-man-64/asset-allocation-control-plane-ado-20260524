from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "azure-devops" / "finalize-migration-cutover.ps1"


def test_finalize_cutover_manages_required_azure_devops_resources() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    for variable_group in [
        "vg-aa-prod-shared",
        "vg-aa-prod-control-plane",
        "vg-aa-prod-jobs",
        "vg-aa-prod-ui",
        "vg-aa-packaging",
        "vg-aa-prod-secrets-runtime",
        "vg-aa-prod-secrets-packaging",
        "vg-aa-prod-secrets-crossrepo",
    ]:
        assert variable_group in text

    for service_connection in [
        "sc-asset-allocation-prod-acr-push",
        "sc-asset-allocation-prod-deploy",
        "sc-asset-allocation-prod-infra",
        "sc-asset-allocation-package-publish",
    ]:
        assert service_connection in text

    for environment in [
        "prod-package-release",
        "prod-acr-release",
        "prod-infra",
        "prod-control-plane",
        "prod-jobs",
        "prod-ui",
        "prod-rollback",
    ]:
        assert environment in text


def test_finalize_cutover_is_azure_devops_and_key_vault_oriented() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert "keyvault" in text.lower()
    assert "pipelinePermissions" in text
    assert "pipelineschecks" in text
    assert "policy" in text
    assert "gh secret" not in text
    assert "gh variable" not in text
    assert "npm.pkg.github.com" not in text


def test_finalize_cutover_defaults_system_status_key_vault_config_for_control_plane() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert 'SystemStatusAzureDevOpsPatSecretName = "SYSTEM-STATUS-AZURE-DEVOPS-PAT"' in text
    assert "Set-SystemStatusAzureDevOpsDefaults -EnvMap $envMap" in text
    assert 'if ($repoSpec.Repo -eq "asset-allocation-control-plane")' in text
    assert "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL" in text
    assert "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT" in text
    assert "SYSTEM_STATUS_AZURE_DEVOPS_PAT_KEY_VAULT_URL" in text
    assert "https://$vault.vault.azure.net/secrets/$secret" in text


def test_finalize_cutover_normalizes_control_plane_ui_auth_before_sync() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert "$UiBreakGlassVariableNames" in text
    assert "Assert-UiAuthConfiguration -EnvMap $envMap" in text
    assert '$EnvMap["UI_AUTH_PROVIDER"] = "oidc"' in text
    assert '$EnvMap["API_AUTH_SESSION_MODE"] = "bearer"' in text
    assert "API_AUTH_SESSION_MODE=cookie is legacy API cookie mode" in text
    assert "Remove-AdoVariable -GroupName $repoSpec.VariableGroup -Name $key" in text
    assert 'Skipping inactive break-glass secret: $($repoSpec.Repo)/$key' in text


def test_finalize_cutover_creates_security_build_validations_when_available() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    for security_pipeline in [
        "asset-allocation-contracts-security",
        "asset-allocation-runtime-common-security",
        "asset-allocation-control-plane-security",
        "asset-allocation-ui-security",
    ]:
        assert f'SecurityPolicyPipeline = "{security_pipeline}"' in text

    assert "asset-allocation-jobs-security" not in text
    assert "$buildPolicySpecs" in text
    assert "$repoName main security validation" in text
    assert "$repoName PR security validation" in text
    assert "manualQueueOnly = $false" in text
    assert "queueOnSourceUpdateOnly = $true" in text
    assert "refName = \"refs/heads/main\"" in text
