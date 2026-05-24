from __future__ import annotations

import importlib.util
import re
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _provisioner_text() -> str:
    return (_repo_root() / "scripts" / "ops" / "provision" / "provision_entra_oidc.ps1").read_text(encoding="utf-8")


def _cost_guardrails_parameter_builder():
    script = _repo_root() / "scripts" / "ops" / "provision" / "build_cost_guardrails_parameters.py"
    spec = importlib.util.spec_from_file_location("build_cost_guardrails_parameters", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _role_definition_line(text: str, role_value: str) -> str:
    pattern = rf'^\s*\[pscustomobject\]@\{{[^\n]*Value = "{re.escape(role_value)}"[^\n]*$'
    match = re.search(pattern, text, flags=re.MULTILINE)
    assert match is not None, f"missing app role definition for {role_value}"
    return match.group(0)


def test_control_plane_keeps_repo_local_env_bootstrap_scripts() -> None:
    repo_root = _repo_root()
    assert (repo_root / "scripts" / "setup-env.ps1").exists()
    assert (repo_root / "scripts" / "sync-all-to-github.ps1").exists()


def test_interactive_azure_orchestrator_wraps_existing_scripts() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_interactive.ps1"
    text = script.read_text(encoding="utf-8")

    assert "validate_azure_permissions.ps1" in text, (
        "interactive orchestrator must expose the existing Azure permission validation step"
    )
    assert "provision_azure.ps1" in text, "interactive orchestrator must route shared infra through provision_azure.ps1"
    assert 'Add-SwitchArgument -Arguments $sharedArgs -Name "SkipPostgresPrompt" -Enabled $true' in text, (
        "interactive orchestrator must suppress the embedded Postgres prompt when delegating shared infra"
    )
    assert "provision_azure_postgres.ps1" in text, (
        "interactive orchestrator must route Postgres through the dedicated Postgres provisioner"
    )
    assert "configure_cost_guardrails.ps1" in text, (
        "interactive orchestrator must expose the cost guardrails deployment step"
    )
    assert "provision_entra_oidc.ps1" in text, "interactive orchestrator must expose the Entra OIDC provisioning step"
    assert "validate_acr_pull.ps1" in text, (
        "interactive orchestrator must expose the post-provision ACR validation step"
    )


def test_interactive_azure_orchestrator_uses_child_powershell_processes() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_interactive.ps1"
    text = script.read_text(encoding="utf-8")

    assert "Resolve-PowerShellExe" in text, "interactive orchestrator must resolve a child PowerShell executable"
    assert "-ExecutionPolicy Bypass -File $ScriptPath @Arguments" in text, (
        "interactive orchestrator must launch child scripts via a separate PowerShell process"
    )
    assert "Continue to the next step?" in text, (
        "interactive orchestrator must allow the operator to continue after a failed child step"
    )
    assert "Tee-Object -FilePath $logPath" in text, (
        "interactive orchestrator must capture child-script output into step log files"
    )
    assert "Session logs:" in text, "interactive orchestrator must surface the session log directory to the operator"


def test_interactive_azure_orchestrator_offers_azure_devops_sync_for_env_web() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_interactive.ps1"
    text = script.read_text(encoding="utf-8")

    assert "Sync .env.web values to Azure DevOps variables now?" in text, (
        "interactive orchestrator must offer an optional env sync step"
    )
    assert "sync-all-to-azure-devops.ps1" in text, (
        "interactive orchestrator must route Azure DevOps sync through the shared helper"
    )


def test_entra_oidc_provisioner_covers_app_registrations_permissions_and_env_updates() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_entra_oidc.ps1"
    text = script.read_text(encoding="utf-8")

    assert "az ad app create" in text or '"ad", "app", "create"' in text, (
        "Entra provisioner must create app registrations when they do not exist"
    )
    assert "az ad sp create" in text or '"ad", "sp", "create"' in text, (
        "Entra provisioner must create service principals when they do not exist"
    )
    assert "ENTRA_OPERATOR_USER_OBJECT_ID" in text, (
        "Entra provisioner must assign the operator user from ENTRA_OPERATOR_USER_OBJECT_ID"
    )
    assert "appRoleAssignmentRequired" in text, (
        "Entra provisioner must require app-role assignment on the API enterprise app"
    )
    assert "user_impersonation" in text, "Entra provisioner must expose the delegated user_impersonation scope"
    assert "AssetAllocation.AiRelay.Use" in text, "Entra provisioner must create the dedicated AI relay app role"
    assert "AssetAllocation.ResultsReconcile.Run" in text, (
        "Entra provisioner must create the results reconcile service app role"
    )
    assert "AssetAllocation.StrategyPublication.Signal" in text, (
        "Entra provisioner must create the strategy publication signal service app role"
    )
    assert "admin-consent" in text, "Entra provisioner must grant admin consent for the UI delegated permission"
    assert "ASSET_ALLOCATION_API_SCOPE" in text, (
        "Entra provisioner must write the managed-identity API scope back into the env file"
    )
    assert "UI_OIDC_REDIRECT_URI" in text, "Entra provisioner must write the resolved redirect URI into the env file"
    assert "UI_PUBLIC_HOSTNAME" in text, (
        "Entra provisioner must persist the stable UI hostname when custom-domain cutover is configured"
    )
    assert "AI_RELAY_REQUIRED_ROLES" in text, (
        "Entra provisioner must persist the AI relay role requirement into the env file"
    )
    assert 'Get-EnvValueFirst -Keys @("AZURE_CLIENT_ID")' in text, (
        "Entra provisioner must resolve the GitHub Actions Azure client id from env state"
    )
    assert "Deploy Azure client ID:" in text, (
        "Entra provisioner should report which Azure deploy principal receives protected smoke access"
    )
    assert "$deploySpResult = Ensure-ServicePrincipal -AppId $deployAzureClientId" in text, (
        "Entra provisioner must resolve the GitHub Actions deploy service principal"
    )
    assert "-PrincipalObjectId $deployServicePrincipal.id `" in text, (
        "Entra provisioner must assign the API access app role to the GitHub Actions deploy principal"
    )
    assert "Resolve-ManagedIdentityClientId" in text, (
        "Entra provisioner must resolve the ACR pull managed identity client id so it can reject AZURE_CLIENT_ID drift"
    )
    assert "$deployAzureClientId -eq $acrPullIdentityClientId" in text, (
        "Entra provisioner must fail when AZURE_CLIENT_ID points at the runtime ACR pull identity"
    )
    assert "Set AZURE_CLIENT_ID to the GitHub Actions Azure app registration client id" in text, (
        "Entra provisioner should explain how to fix an ACR-pull-versus-deploy-client-id mismatch"
    )
    assert 'Get-EnvValueFirst -Keys @("JOB_CONTROL_IDENTITY_NAME", "JOB_RUNTIME_IDENTITY_NAME")' in text, (
        "Entra provisioner must resolve the job-control managed identity separately from the ACR pull identity"
    )
    assert "logoutUrl = $PublicPostLogoutRedirectUri" in text, (
        "Entra provisioner must register the logout-complete landing route on the UI app registration"
    )
    assert "/auth/logout-complete" in text, (
        "Entra provisioner must derive the logout-complete landing path from the UI redirect origin"
    )


def test_entra_oidc_provisioner_defines_safe_trade_desk_and_account_policy_roles() -> None:
    text = _provisioner_text()
    expected_operator_tiers = {
        "AssetAllocation.TradeDesk.Read": "Baseline",
        "AssetAllocation.TradeDesk.Preview": "Admin",
        "AssetAllocation.TradeDesk.Place": "Destructive",
        "AssetAllocation.TradeDesk.Cancel": "Destructive",
        "AssetAllocation.TradeDesk.Live": "Destructive",
        "AssetAllocation.AccountPolicy.Read": "Baseline",
        "AssetAllocation.AccountPolicy.Write": "Admin",
        "AssetAllocation.TradeConfirmation.Release": "Destructive",
    }

    access_line = _role_definition_line(text, "AssetAllocation.Access")
    assert 'AllowedMemberTypes = @("User", "Application")' in access_line, (
        "Access must remain assignable to deploy/runtime service principals"
    )

    for role_value, expected_tier in expected_operator_tiers.items():
        line = _role_definition_line(text, role_value)
        assert f'OperatorGrantTier = "{expected_tier}"' in line, (
            f"{role_value} has the wrong default operator grant tier"
        )


def test_entra_oidc_provisioner_defaults_app_roles_to_user_only() -> None:
    text = _provisioner_text()
    default_member_type_function = text[
        text.index("function Get-AppRoleAllowedMemberTypes") : text.index("function Get-OperatorGrantTier")
    ]

    assert 'return @("User")' in default_member_type_function, (
        "app roles without an explicit member-type override must default to user-only"
    )
    assert 'return @("User", "Application")' not in default_member_type_function, (
        "omitted AllowedMemberTypes must not make a role application-assignable"
    )

    application_assignable_roles = {
        role_value
        for role_value, member_types in re.findall(
            r'Value = "(AssetAllocation\.[^"]+)";[^\n]*AllowedMemberTypes = @\(([^)]*)\)',
            text,
        )
        if "Application" in member_types
    }
    assert application_assignable_roles == {
        "AssetAllocation.Access",
        "AssetAllocation.AiRelay.Use",
        "AssetAllocation.ResultsReconcile.Run",
        "AssetAllocation.StrategyPublication.Signal",
    }, "only deploy/runtime-required roles should be application-assignable"

    for role_value in {"AssetAllocation.ResultsReconcile.Run", "AssetAllocation.StrategyPublication.Signal"}:
        line = _role_definition_line(text, role_value)
        assert 'AllowedMemberTypes = @("Application")' in line, (
            f"{role_value} must be application-only so it cannot be assigned to operator users"
        )
        assert 'OperatorGrantTier = "None"' in line, (
            f"{role_value} must not be granted as a baseline, admin, or destructive operator role"
        )


def test_entra_oidc_provisioner_operator_high_power_roles_are_opt_in() -> None:
    text = _provisioner_text()
    expected_operator_tiers = {
        "AssetAllocation.Access": "Baseline",
        "AssetAllocation.AiRelay.Use": "Baseline",
        "AssetAllocation.System.Read": "Baseline",
        "AssetAllocation.System.Logs.Read": "Baseline",
        "AssetAllocation.System.Operate": "Admin",
        "AssetAllocation.RuntimeConfig.Write": "Admin",
        "AssetAllocation.Jobs.Operate": "Admin",
        "AssetAllocation.Purge.Write": "Destructive",
        "AssetAllocation.Notifications.Read": "Baseline",
        "AssetAllocation.Notifications.Write": "Admin",
        "AssetAllocation.DataDiscovery.Read": "Baseline",
        "AssetAllocation.DataDiscovery.Write": "Admin",
        "AssetAllocation.Quiver.Read": "Baseline",
        "AssetAllocation.TradeDesk.Read": "Baseline",
        "AssetAllocation.TradeDesk.Preview": "Admin",
        "AssetAllocation.TradeDesk.Place": "Destructive",
        "AssetAllocation.TradeDesk.Cancel": "Destructive",
        "AssetAllocation.TradeDesk.Live": "Destructive",
        "AssetAllocation.AccountPolicy.Read": "Baseline",
        "AssetAllocation.AccountPolicy.Write": "Admin",
        "AssetAllocation.TradeConfirmation.Release": "Destructive",
        "AssetAllocation.ETrade.Trade": "Destructive",
        "AssetAllocation.Schwab.Trade": "Destructive",
        "AssetAllocation.Alpaca.Trade": "Destructive",
        "AssetAllocation.Kalshi.Trade": "Destructive",
    }

    for role_value, expected_tier in expected_operator_tiers.items():
        line = _role_definition_line(text, role_value)
        assert f'OperatorGrantTier = "{expected_tier}"' in line, f"{role_value} has the wrong operator grant tier"

    service_only_roles = {"AssetAllocation.ResultsReconcile.Run", "AssetAllocation.StrategyPublication.Signal"}
    role_lines = re.findall(
        r'^\s*\[pscustomobject\]@\{[^\n]*Value = "AssetAllocation\.[^"]+"[^\n]*$',
        text,
        flags=re.MULTILINE,
    )
    assert role_lines
    for line in role_lines:
        role_value = re.search(r'Value = "(AssetAllocation\.[^"]+)"', line).group(1)
        if role_value in service_only_roles:
            assert 'OperatorGrantTier = "None"' in line, (
                f"{role_value} must be intentionally skipped for operator role assignment"
            )
        else:
            assert 'OperatorGrantTier = "None"' not in line, (
                "operator-grantable Asset Allocation app roles must declare an explicit grant tier"
            )

    assert "[switch]$GrantOperatorAdminRoles" in text, (
        "admin operator roles must require an explicit provisioning switch"
    )
    assert "[switch]$GrantOperatorDestructiveRoles" in text, (
        "destructive operator roles must require an explicit provisioning switch"
    )
    assert "Should-AssignOperatorRole" in text, "operator assignment must be centralized through the tier policy"
    assert "-GrantAdminRoles ([bool]$GrantOperatorAdminRoles)" in text, "admin roles must be gated by the admin switch"
    assert "-GrantDestructiveRoles ([bool]$GrantOperatorDestructiveRoles)" in text, (
        "destructive roles must be gated by the destructive switch"
    )
    assert "operatorRoleAssignmentsSkipped" in text, (
        "provisioning output should report roles intentionally skipped by default"
    )
    assert "AssignToOperator" not in text, (
        "boolean operator grants should not obscure baseline/admin/destructive intent"
    )


def test_entra_oidc_provisioner_assigns_results_reconcile_roles_to_job_control_identity() -> None:
    text = _provisioner_text()

    assert "[string]$JobControlIdentityName" in text, (
        "results reconcile service roles must target the job-control managed identity"
    )
    assert "$jobControlIdentityPrincipalId = Resolve-ManagedIdentityPrincipalId -IdentityName $JobControlIdentityName" in text
    assert "-PrincipalObjectId $jobControlIdentityPrincipalId `" in text
    assert "$apiConfig.ResultsReconcileAppRoleId" in text
    assert "$apiConfig.StrategyPublicationSignalAppRoleId" in text
    assert "$managedIdentityPrincipalId = Resolve-ManagedIdentityPrincipalId -IdentityName $AcrPullIdentityName" not in text, (
        "the ACR pull identity must not be treated as the runtime API caller"
    )
    assert "jobControlResultsReconcileRoleAssignmentCreated" in text
    assert "jobControlStrategyPublicationSignalRoleAssignmentCreated" in text


def test_entra_oidc_provisioner_pages_app_role_assignment_lookup() -> None:
    text = _provisioner_text()

    assert 'PSObject.Properties["@odata.nextLink"]' in text, (
        "app-role assignment lookup must follow Microsoft Graph pagination"
    )
    assert "while (-not [string]::IsNullOrWhiteSpace($url))" in text, (
        "app-role assignment lookup must keep reading Graph pages until no nextLink remains"
    )
    assert "Invoke-GraphJson -Method GET -Url $url" in text, (
        "pagination must request the current page URL rather than a fixed first page"
    )


def test_entra_oidc_provisioner_auto_resolves_and_persists_operator_user() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_entra_oidc.ps1"
    text = script.read_text(encoding="utf-8")

    assert "Resolve-OperatorUserAssignment" in text, "Entra provisioner must centralize operator-user resolution"
    assert '"ad", "signed-in-user", "show"' in text, (
        "Entra provisioner must auto-resolve the signed-in operator user when the env is blank"
    )
    assert "Operator user source:" in text, "Entra provisioner should report how the operator user was resolved"
    assert "ENTRA_OPERATOR_USER_OBJECT_ID  = $OperatorUserObjectId" in text, (
        "Entra provisioner must persist the resolved operator user object ID back into the env file"
    )
    assert "Invoke-WithRetry" in text, "Entra provisioner must retry eventually consistent Entra operations"
    assert "Creating service principal for appId" in text, (
        "Entra provisioner should log service-principal creation attempts"
    )
    assert '"--body", "@$tempBodyPath"' in text, (
        "Entra provisioner must send Graph write payloads via a temp file for Windows-safe az rest calls"
    )
    assert '[AllowEmptyString()][string]$ExplicitRedirectUri = ""' in text, (
        "Entra provisioner must allow an empty explicit redirect URI so it can derive the callback automatically"
    )
    assert '[string]$UiContainerAppName = ""' in text, (
        "Entra provisioner must allow the UI Container App name to override redirect discovery"
    )
    assert '[string]$UiPublicHostname = ""' in text, (
        "Entra provisioner must allow an explicit stable UI hostname to override redirect discovery"
    )
    assert 'Write-Host "UI container app: $UiContainerAppName"' in text, (
        "Entra provisioner should report which UI Container App drives redirect discovery"
    )
    assert 'Write-Host "UI public hostname:' in text, (
        "Entra provisioner should report whether redirect discovery is using a stable UI hostname"
    )
    assert 'return "https://$candidateHost/auth/callback"' in text, (
        "Entra provisioner must derive the public callback from the stable UI hostname when configured"
    )
    assert '"--query", "properties.configuration.ingress.fqdn"' in text, (
        "Entra provisioner must resolve the redirect from the UI Container App ingress FQDN"
    )
    assert 'return "https://$($uiIngressFqdn.Output.Trim())/auth/callback"' in text, (
        "Entra provisioner must derive the public callback from the UI Container App FQDN"
    )


def test_permission_validator_allows_signed_in_user_fallback_for_operator_assignment() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "validate" / "validate_azure_permissions.ps1"
    text = script.read_text(encoding="utf-8")

    assert "Resolve-SignedInUser" in text, "Azure permission validation must support the signed-in-user fallback"
    assert '"ad", "signed-in-user", "show"' in text, (
        "Azure permission validation must probe the signed-in user when ENTRA_OPERATOR_USER_OBJECT_ID is unset"
    )
    assert "auto-resolved from signed-in user" in text, (
        "Azure permission validation should report when the operator user was auto-resolved"
    )
    assert "applications?`$top=1" in text, (
        "Azure permission validation must keep the Graph application read probe Windows-safe"
    )
    assert "servicePrincipals?`$top=1" in text, (
        "Azure permission validation must keep the Graph service principal read probe Windows-safe"
    )
    assert "users/${OperatorUserObjectId}?`$select=" in text, (
        "Azure permission validation must delimit the operator user variable safely in the Graph user probe"
    )


def test_permission_validator_supports_release_scenario() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "validate" / "validate_azure_permissions.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[ValidateSet("Standard", "Release")][string]$Scenario = "Standard"' in text, (
        "Azure permission validation must expose a release-specific scenario switch"
    )
    assert "-Scenario <Standard|Release>" in text, (
        "Azure permission validation usage should document the release scenario"
    )
    assert '$Scenario -eq "Release"' in text, (
        "Azure permission validation must branch into a release-specific validation path"
    )
    assert 'Add-Result -Name "Resource group exists"' in text, (
        "Release validation must verify resource-group visibility"
    )
    assert 'Add-Result -Name "ACR role assignment mode"' in text, (
        "Release validation must report the registry permission mode before selecting ACR roles"
    )
    assert 'Add-Result -Name "Deploy SP has ACR push role"' in text, (
        "Release validation must verify ACR push access for the release service principal"
    )
    assert "Get-AcrRepositoryRoleSatisfiers" in text, (
        "Release validation must accept the correct role family for legacy RBAC and ABAC-enabled ACRs"
    )
    assert 'Add-Result -Name "Deploy SP has ACR Reader"' in text, (
        "Release validation must verify ACR Reader access while workflows still use az acr show/login"
    )


def test_permission_validator_initializes_standard_acr_role_assignment_mode() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "validate" / "validate_azure_permissions.ps1"
    text = script.read_text(encoding="utf-8")

    standard_path = text[text.index('$rgId = "') : text.index('$apiRuntimeIdentityId = ""')]

    assert '$acrRoleAssignmentMode = ""' in standard_path, (
        "Standard Azure permission validation must initialize ACR role-assignment mode under StrictMode"
    )
    assert (
        "$acrRoleAssignmentMode = Get-AcrRoleAssignmentMode -RegistryName $AcrName -ResourceGroupName $ResourceGroup"
        in standard_path
    ), "Standard Azure permission validation must resolve ACR role-assignment mode before role checks"


def test_shared_provisioner_grants_release_acr_rbac_to_github_oidc_principal() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert "function Ensure-GitHubActionsAcrReleaseRbac" in text, (
        "Shared Azure provisioning must centralize release ACR RBAC for the GitHub OIDC service principal"
    )
    assert "function Get-AcrRepositoryRoleName" in text, (
        "Shared Azure provisioning must choose the ACR push role from the registry permission mode"
    )
    assert 'if ($Access -eq "Push") { return "Container Registry Repository Writer" }' in text, (
        "Shared Azure provisioning must grant the ABAC repository writer role for release image push"
    )
    assert 'if ($Access -eq "Push") { return "AcrPush" }' in text, (
        "Shared Azure provisioning must keep AcrPush for legacy RBAC registries"
    )
    assert "-AcrRoleAssignmentMode $acrRoleAssignmentMode" in text, (
        "Shared Azure provisioning must pass the registry permission mode into release ACR RBAC"
    )
    assert "-RoleName $pushRoleName" in text, "Shared Azure provisioning must grant the selected push role on the ACR"
    assert "function Test-WorkflowsRequireAcrReader" in text, (
        "Shared Azure provisioning must only grant Reader while workflows still need az acr show/login"
    )
    assert '-RoleName "Reader"' in text, (
        "Shared Azure provisioning must be able to grant ACR-scoped Reader when workflow commands require it"
    )


def test_permission_validator_checks_api_log_analytics_reader_access() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "validate" / "validate_azure_permissions.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$LogAnalyticsWorkspaceName = ""' in text, (
        "Azure permission validation must accept the Log Analytics workspace name"
    )
    assert '"LOG_ANALYTICS_WORKSPACE_NAME"' in text, (
        "Azure permission validation must resolve the workspace name from env config"
    )
    assert "az monitor log-analytics workspace show" in text, (
        "Azure permission validation must resolve the workspace resource id"
    )
    assert 'Add-Result -Name "API runtime identity has Log Analytics Reader"' in text, (
        "Azure permission validation must fail when API runtime log-read access is missing"
    )
    assert '"Log Analytics Reader", "Log Analytics Contributor", "Contributor", "Owner"' in text, (
        "Azure permission validation must recognize built-in log-reader access and stronger explicit roles"
    )
    assert 'Add-Result -Name "API runtime identity has Azure Monitor metrics read"' in text, (
        "Azure permission validation must fail when API runtime metrics-read access is missing"
    )
    assert '"Monitoring Reader", "Reader", "Contributor", "Owner"' in text, (
        "Azure permission validation must recognize built-in metrics-reader access and stronger explicit roles"
    )


def test_shared_provisioner_uses_workspace_safe_log_analytics_retention() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert "[int]$LogAnalyticsRetentionInDays = 30" in text, (
        "Shared Azure provisioning must default Log Analytics retention to a valid value for the workspace SKU"
    )
    assert "Resolve-LogAnalyticsRetentionTarget" in text, (
        "Shared Azure provisioning must compute an effective Log Analytics retention target"
    )
    assert "Configuring Log Analytics retention: requested=" in text, (
        "Shared Azure provisioning must log the requested and effective Log Analytics retention"
    )


def test_shared_provisioner_configures_schwab_token_refresh_job() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$SchwabTokenRefreshJobName = "schwab-token-refresh"' in text
    assert "function Ensure-SchwabTokenRefreshJob" in text
    assert '"--cron-expression", "*/10 * * * *"' in text
    assert '"--args", "-m", "scripts.ops.schwab_refresh"' in text
    assert "SCHWAB_TOKEN_STORE_CONTAINER=$SchwabTokenStoreContainer" in text
    assert '$etradeTokenStoreContainer = Get-EnvValue -Key "ETRADE_TOKEN_STORE_CONTAINER"' in text
    assert '$etradeTokenStoreContainer = "etrade-oauth"' in text
    assert "POSTGRES_DSN=secretref:backtest-pg-dsn" in text
    assert "AZURE_CLIENT_ID=$JobControlIdentityClientId" in text
    assert "SCHWAB_PENDING_AUTH_TTL_SECONDS=$SchwabPendingAuthTtlSeconds" in text
    assert "AZURE_STORAGE_CONNECTION_STRING=secretref:azure-storage-connection-string" not in text
    assert "GMAIL_APP_PASSWORD=secretref:gmail-app-password" in text
    assert "@{ Name = $JobControlIdentityName; PrincipalId = $jobControlIdentityPrincipalId }" in text
    assert "Resolve-ControlPlaneRuntimeImage" in text


def test_shared_provisioner_creates_broker_connection_maintainer_state_container() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$BrokerConnectionMaintainerStateContainer = "broker-connection-maintainer"' in text
    assert '[string]$BrokerConnectionMaintainerStateBlobName = "state.json"' in text
    assert (
        '$brokerConnectionMaintainerStateContainer = Get-EnvValue -Key "BROKER_CONNECTION_MAINTAINER_STATE_CONTAINER"'
        in text
    )
    assert "$brokerConnectionMaintainerStateContainer = $BrokerConnectionMaintainerStateContainer" in text
    assert "$StorageContainers += $brokerConnectionMaintainerStateContainer" in text
    assert "brokerConnectionMaintainerStateContainer" in text
    assert "brokerConnectionMaintainerStateBlobName" in text


def test_shared_provisioner_supports_parallel_private_runtime_and_network_smoke() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert '[string]$VnetContainerAppsEnvironmentName = "asset-allocation-env-vnet"' in text, (
        "Shared Azure provisioning must expose the parallel VNet Container Apps environment name"
    )
    assert '[string]$VnetName = "asset-allocation-vnet-prod"' in text, (
        "Shared Azure provisioning must expose the standalone production VNet name"
    )
    assert "[switch]$DisablePublicDataPlaneAccess" in text, (
        "Shared Azure provisioning must allow the private data plane cutover to disable public access explicitly"
    )
    assert "function Ensure-ParallelPrivateRuntime" in text, (
        "Shared Azure provisioning must centralize the workload-profiles VNet runtime creation flow"
    )
    assert "az network nat gateway create" in text, (
        "Shared Azure provisioning must provision a NAT Gateway for explicit ACA egress ownership"
    )
    assert "--infrastructure-subnet-resource-id $acaSubnetId" in text, (
        "Shared Azure provisioning must create the VNet-backed Container Apps environment on the delegated subnet"
    )
    assert "privatelink.blob.core.windows.net" in text, (
        "Shared Azure provisioning must create the blob private DNS zone"
    )
    assert "privatelink.dfs.core.windows.net" in text, "Shared Azure provisioning must create the dfs private DNS zone"
    assert "privatelink.postgres.database.azure.com" in text, (
        "Shared Azure provisioning must create the Postgres private DNS zone"
    )
    assert "privatelink.azurecr.io" in text, "Shared Azure provisioning must create the ACR private DNS zone"
    assert '-GroupId "registry"' in text, (
        "Shared Azure provisioning must create the ACR private endpoint with the registry group"
    )
    assert "--sku Premium" in text, "Shared Azure provisioning must support ACR Premium for private endpoint support"
    assert "az network private-endpoint create" in text, (
        "Shared Azure provisioning must create private endpoints for the private data plane"
    )
    assert '"network", "private-link-resource", "list"' in text, (
        "Shared Azure provisioning must fail fast when the current Postgres server cannot expose the required private link group"
    )
    assert "Replace or reconfigure the server in this phase instead of weakening the target topology." in text, (
        "Shared Azure provisioning must explain the fallback when Postgres private link is unavailable"
    )
    assert '"containerapp", "job", "create"' in text, (
        "Shared Azure provisioning must create the in-environment smoke job"
    )
    assert 'networkSmokeDigest = "sha256:' in text and "docker.io/library/busybox@$networkSmokeDigest" in text, (
        "Shared Azure provisioning must pin the network smoke job diagnostic image by immutable digest"
    )
    assert "az acr import" in text, (
        "Shared Azure provisioning should mirror the pinned smoke image into ACR when identity bootstrap allows it"
    )
    assert "--registry-identity" in text, (
        "Shared Azure provisioning should configure the smoke job to pull the mirrored image through managed identity"
    )
    assert "busybox:1.36" not in text, "Shared Azure provisioning must not use mutable diagnostic image tags"
    assert "Ensure parallel VNet Container Apps environment exists: ${VnetContainerAppsEnvironmentName}?" in text, (
        "Shared Azure provisioning must prompt for the parallel VNet runtime separately from the legacy public environment"
    )
    assert "[switch]$SkipParallelPrivateRuntime" in text, (
        "Shared Azure provisioning must allow recovery workflows to defer private-runtime provisioning"
    )
    assert (
        "Skipping parallel VNet Container Apps environment because -SkipParallelPrivateRuntime was supplied." in text
    ), "Shared Azure provisioning must make private-runtime skips explicit in logs"
    assert "containerAppsEnvironmentVnetName" in text, (
        "Shared Azure provisioning outputs must expose the parallel VNet environment name"
    )
    assert "networkSmokeJobName" in text, "Shared Azure provisioning outputs must expose the smoke job resource name"
    assert "apiRuntimeIdentityName" in text, "Shared Azure provisioning outputs must expose the API runtime identity"
    assert "Asset Allocation ACA Operator" in text, (
        "Shared Azure provisioning must replace RG Contributor job-start behavior with a narrow custom role"
    )
    assert '"Microsoft.OperationalInsights/workspaces/query/read"' not in text, (
        "ACA operator role must not rely on misleading generic Log Analytics query permissions"
    )
    assert '--query "{customerId:customerId,id:id}"' in text, (
        "Shared Azure provisioning must resolve the Log Analytics workspace resource id"
    )
    assert '-RoleName "Log Analytics Reader"' in text, (
        "API runtime identity must receive built-in Log Analytics Reader for console log queries"
    )
    assert "-Scope $lawWorkspaceResourceId" in text, (
        "Log Analytics Reader must be scoped to the workspace, not only the resource group"
    )
    assert '-RoleName "Monitoring Reader"' in text, (
        "API runtime identity must receive built-in Monitoring Reader for Azure Monitor metrics"
    )
    assert "Monitoring Reader assignment summary" in text, (
        "Shared Azure provisioning must report API runtime metrics-read role assignment status"
    )
    assert "Storage Blob Data Contributor granted to $AcrPullIdentityName" not in text, (
        "ACR pull identity must not receive storage data-plane permissions"
    )


def test_infra_shared_workflow_passes_parallel_private_runtime_inputs() -> None:
    repo_root = _repo_root()
    workflow = repo_root / "azure-pipelines" / "infra-shared-prod.yml"
    text = workflow.read_text(encoding="utf-8")

    assert "deploy/cost_guardrails.bicep" in text
    assert "build_cost_guardrails_parameters.py" in text
    assert "az deployment sub validate" in text
    assert "az deployment sub create" in text
    assert '--location "${AZURE_LOCATION}"' in text
    assert '--parameters "@${parameter_file}"' in text
    assert "--parameters @deploy/cost_guardrails.json" not in text
    assert "az deployment group validate" not in text
    assert "az deployment group create" not in text


def test_cost_guardrails_parameter_builder_outputs_arm_parameter_values() -> None:
    builder = _cost_guardrails_parameter_builder()

    payload = builder.build_parameter_payload(
        {
            "COST_GUARDRAILS_CONTACT_EMAILS": "ops@example.com, finops@example.com",
            "COST_GUARDRAILS_NOTIFICATION_EMAIL": "ops@example.com",
            "COST_GUARDRAILS_RESOURCE_GROUP": "rg-aa-prod",
            "COST_GUARDRAILS_START_DATE": "2026-05-01T00:00:00Z",
            "COST_GUARDRAILS_END_DATE": "2031-05-01T00:00:00Z",
            "COST_GUARDRAILS_ANOMALY_ALERT_ENABLED": "false",
            "COST_GUARDRAILS_ANOMALY_ALERT_HOUR_OF_DAY": "9",
        }
    )

    parameters = payload["parameters"]
    assert payload["$schema"].endswith("deploymentParameters.json#")
    assert parameters["contactEmails"]["value"] == ["ops@example.com", "finops@example.com"]
    assert parameters["notificationEmail"]["value"] == "ops@example.com"
    assert parameters["resourceGroupFilterValues"]["value"] == ["rg-aa-prod"]
    assert parameters["startDate"]["value"] == "2026-05-01T00:00:00Z"
    assert parameters["endDate"]["value"] == "2031-05-01T00:00:00Z"
    assert parameters["anomalyAlertEnabled"]["value"] is False
    assert parameters["anomalyAlertHourOfDay"]["value"] == 9
    assert parameters["budgetDefinitions"]["value"][0]["name"] == "asset-allocation-container-apps"


def test_cost_guardrails_parameter_builder_caps_default_end_date_at_five_years() -> None:
    builder = _cost_guardrails_parameter_builder()

    payload = builder.build_parameter_payload({"COST_GUARDRAILS_START_DATE": "2026-05-01T00:00:00Z"})

    assert payload["parameters"]["endDate"]["value"] == "2031-05-01T00:00:00Z"


def test_cost_guardrails_parameter_builder_rejects_too_long_scheduled_action_window() -> None:
    builder = _cost_guardrails_parameter_builder()

    try:
        builder.build_parameter_payload(
            {
                "COST_GUARDRAILS_START_DATE": "2026-05-01T00:00:00Z",
                "COST_GUARDRAILS_END_DATE": "2036-05-01T00:00:00Z",
            }
        )
    except ValueError as exc:
        assert "no more than 5 years" in str(exc)
    else:
        raise AssertionError("Expected overlong cost guardrail date window to be rejected.")


def test_cost_guardrails_parameter_builder_rejects_end_date_before_start_date() -> None:
    builder = _cost_guardrails_parameter_builder()

    try:
        builder.build_parameter_payload(
            {
                "COST_GUARDRAILS_START_DATE": "2026-05-01T00:00:00Z",
                "COST_GUARDRAILS_END_DATE": "2026-04-01T00:00:00Z",
            }
        )
    except ValueError as exc:
        assert "on or after" in str(exc)
    else:
        raise AssertionError("Expected inverted cost guardrail date window to be rejected.")


def test_cost_guardrails_bicep_uses_valid_scheduled_action_names() -> None:
    repo_root = _repo_root()
    bicep = repo_root / "deploy" / "cost_guardrails.bicep"
    text = bicep.read_text(encoding="utf-8")

    assert "@maxLength(25)\nparam anomalyAlertName string = 'aa-cost-anomaly'" in text
    assert len("aa-cost-anomaly") <= 25
    assert "@maxLength(25)\nparam anomalyAlertDisplayName string = 'AA Cost Anomaly'" in text
    assert "param anomalyAlertDisplayName string = 'AA Cost Anomaly'" in text
    assert len("AA Cost Anomaly") <= 25


def test_cost_guardrails_powershell_wrapper_resolves_repo_root_from_nested_script_path() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "configure_cost_guardrails.ps1"
    text = script.read_text(encoding="utf-8")

    assert 'Join-Path $scriptDir "..\\..\\.."' in text
    assert 'Join-Path $repoRoot "deploy/cost_guardrails.bicep"' in text
    assert "AddYears(5)" in text


def test_postgres_provisioner_persists_env_outputs() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure_postgres.ps1"
    text = script.read_text(encoding="utf-8")

    assert "function Set-EnvValues" in text, (
        "Postgres provisioner must persist resolved database settings back into the active env file"
    )
    assert "[int]$StorageSizeGiB = 256" in text, "Postgres provisioner must default to the production storage target"
    assert '[string]$StorageAutoGrow = "Enabled"' in text, "Postgres provisioner must default storage autogrow on"
    assert '"--storage-auto-grow", $StorageAutoGrow' in text, (
        "Postgres provisioner must pass the autogrow setting during server creation"
    )
    assert "POSTGRES_STORAGE_AUTO_GROW" in text, (
        "Postgres provisioner must read and persist the storage autogrow env setting"
    )
    assert "Existing Postgres storage is ${currentStorageSizeGiB} GiB, above requested ${StorageSizeGiB} GiB" in text, (
        "Postgres provisioner must warn and skip impossible storage downsizes"
    )
    assert "POSTGRES_SERVER_NAME       = $ServerName" in text, (
        "Postgres provisioner must write the resolved server name back into the env file"
    )
    assert "POSTGRES_DATABASE_NAME     = $DatabaseName" in text, (
        "Postgres provisioner must write the resolved database name back into the env file"
    )
    assert "POSTGRES_STORAGE_SIZE_GIB  = $effectiveStorageSizeGiB" in text, (
        "Postgres provisioner must write the effective storage size back into the env file"
    )
    assert "POSTGRES_STORAGE_AUTO_GROW = $StorageAutoGrow" in text, (
        "Postgres provisioner must write the storage autogrow setting back into the env file"
    )
    assert "POSTGRES_ADMIN_USER        = $AdminUser" in text, (
        "Postgres provisioner must write the admin username back into the env file"
    )
    assert 'Write-Host "POSTGRES_DSN source: $persistedDsnSource"' in text, (
        "Postgres provisioner should report which credential was written into POSTGRES_DSN"
    )


def test_shared_provisioner_passes_env_file_to_postgres_and_syncs_azure_devops() -> None:
    repo_root = _repo_root()
    script = repo_root / "scripts" / "ops" / "provision" / "provision_azure.ps1"
    text = script.read_text(encoding="utf-8")

    assert "function Sync-EnvWebToAzureDevOps" in text, (
        "Shared Azure provisioner must centralize .env.web synchronization"
    )
    assert "EnvFile              = $envPath" in text, (
        "Shared Azure provisioner must pass the active env file through to the Postgres provisioner"
    )
    assert "[int]$PostgresStorageSizeGiB = 256" in text, (
        "Shared Azure provisioner must default Postgres storage to the production target"
    )
    assert '[string]$PostgresStorageAutoGrow = "Enabled"' in text, (
        "Shared Azure provisioner must default Postgres storage autogrow on"
    )
    assert "StorageAutoGrow      = $PostgresStorageAutoGrow" in text, (
        "Shared Azure provisioner must pass the autogrow setting to the Postgres provisioner"
    )
    assert 'Join-Path $repoRoot "scripts\\sync-all-to-azure-devops.ps1"' in text, (
        "Shared Azure provisioner must sync Azure DevOps variables through the repo-local helper"
    )
    assert "Sync-EnvWebToAzureDevOps -EnvPath $envPath" in text, (
        "Shared Azure provisioner must sync Azure DevOps after the Postgres step updates .env.web"
    )
    assert "Configure-AiRelayBootstrap" in text, "Shared Azure provisioner must expose the AI relay bootstrap helper"
    assert "ai-relay-api-key" in text, "Shared Azure provisioner must set the AI relay secret on the API container app"
    assert "deploy\\azure_openai.bicep" in text, (
        "Shared Azure provisioner must deploy Azure OpenAI through the repo-owned Bicep module"
    )
    assert "AI_RELAY_PROVIDER=azure_openai" in text, (
        "Shared Azure provisioner must support the managed-identity Azure OpenAI relay provider"
    )


def test_azure_openai_bicep_hardens_account_and_assigns_runtime_identity() -> None:
    repo_root = _repo_root()
    bicep = repo_root / "deploy" / "azure_openai.bicep"
    text = bicep.read_text(encoding="utf-8")

    assert "kind: 'OpenAI'" in text
    assert "disableLocalAuth: true" in text
    assert "storedCompletionsDisabled: true" in text
    assert "publicNetworkAccess: 'Enabled'" in text
    assert "name: 'S0'" in text
    assert "deploymentName string = 'gpt-5.4-mini'" in text
    assert "modelVersion string = '2026-03-17'" in text
    assert "deploymentSkuName string = 'GlobalStandard'" in text
    assert "'5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'" in text
    assert "apiRuntimePrincipalId" in text
