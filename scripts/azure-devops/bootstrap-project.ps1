param(
    [string]$OrganizationUrl = "https://dev.azure.com/rdprokes",
    [string]$Project = "AdaptiveAssetAllocation",
    [string]$FeedName = "asset-allocation-packages",
    [string]$KeyVaultName = "kv-aa-prod-rdprokes",
    [string]$KeyVaultBootstrapSecretName = "bootstrap-placeholder",
    [string]$AzureResourceGroup = "AssetAllocationRG",
    [string]$AzureLocation = "eastus",
    [string]$AcrName = "assetallocationacr",
    [string]$SubscriptionId = "",
    [string]$SubscriptionName = "",
    [string]$TenantId = "",
    [string]$KeyVaultServiceConnectionId = "",
    [switch]$ProvisionAzureResources,
    [switch]$AuthorizeServiceConnectionsForAllPipelines,
    [switch]$CreatePipelines,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Assert-Command {
    param([string]$Name)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "$Name is required on PATH."
    }
}

function Invoke-Ado {
    param(
        [string]$Area,
        [string]$Resource,
        [hashtable]$RouteParameters = @{},
        [string]$Method = "GET",
        [object]$Body = $null,
        [string]$ApiVersion = "7.1"
    )

    $args = @(
        "devops", "invoke",
        "--organization", $OrganizationUrl,
        "--area", $Area,
        "--resource", $Resource,
        "--api-version", $ApiVersion,
        "--http-method", $Method,
        "--output", "json"
    )

    if ($RouteParameters.Count -gt 0) {
        $args += "--route-parameters"
        foreach ($entry in $RouteParameters.GetEnumerator()) {
            $args += ("{0}={1}" -f $entry.Key, $entry.Value)
        }
    }

    $tempPath = $null
    if ($null -ne $Body) {
        $tempPath = Join-Path ([System.IO.Path]::GetTempPath()) ("ado-body-{0}.json" -f ([System.Guid]::NewGuid()))
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($tempPath, ($Body | ConvertTo-Json -Depth 20), $utf8NoBom)
        $args += @("--in-file", $tempPath)
    }

    try {
        if ($DryRun -and $Method -ne "GET") {
            Write-Host ("DRY RUN az {0}" -f ($args -join " ")) -ForegroundColor Yellow
            return $null
        }
        $json = & az @args
        if (-not $?) {
            throw "az devops invoke failed for $Area/$Resource"
        }
        if ([string]::IsNullOrWhiteSpace(($json | Out-String).Trim())) {
            return $null
        }
        return ($json | ConvertFrom-Json)
    }
    finally {
        if ($tempPath -and (Test-Path -LiteralPath $tempPath)) {
            Remove-Item -LiteralPath $tempPath -Force
        }
    }
}

function Invoke-AzJson {
    param(
        [string[]]$Arguments,
        [switch]$AllowFailure
    )

    $errPath = Join-Path ([System.IO.Path]::GetTempPath()) ("az-error-{0}.txt" -f ([System.Guid]::NewGuid()))
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $output = & az @Arguments 2> $errPath
        $exitCode = $LASTEXITCODE
        $stderr = if (Test-Path -LiteralPath $errPath) { (Get-Content -LiteralPath $errPath -Raw -ErrorAction SilentlyContinue) } else { "" }
        $text = ($output | Out-String).Trim()
        if ($exitCode -ne 0) {
            if ($AllowFailure) {
                return $null
            }
            throw ("az {0} failed: {1} {2}" -f ($Arguments -join " "), $text, $stderr)
        }
        if ([string]::IsNullOrWhiteSpace($text)) {
            return $null
        }
        return ($text | ConvertFrom-Json)
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        if (Test-Path -LiteralPath $errPath) {
            Remove-Item -LiteralPath $errPath -Force
        }
    }
}

function Get-AzureContext {
    $account = Invoke-AzJson -Arguments @("account", "show", "--output", "json")
    $effectiveSubscriptionId = if ([string]::IsNullOrWhiteSpace($SubscriptionId)) { $account.id } else { $SubscriptionId }
    $effectiveSubscriptionName = if ([string]::IsNullOrWhiteSpace($SubscriptionName)) { $account.name } else { $SubscriptionName }
    $effectiveTenantId = if ([string]::IsNullOrWhiteSpace($TenantId)) { $account.tenantId } else { $TenantId }
    return [pscustomobject]@{
        SubscriptionId = $effectiveSubscriptionId
        SubscriptionName = $effectiveSubscriptionName
        TenantId = $effectiveTenantId
    }
}

function Get-AdoProjectInfo {
    return Invoke-AzJson -Arguments @(
        "devops", "project", "show",
        "--organization", $OrganizationUrl,
        "--project", $Project,
        "--output", "json"
    )
}

function Ensure-AzureResourceGroup {
    $group = Invoke-AzJson -Arguments @("group", "show", "--name", $AzureResourceGroup, "--output", "json") -AllowFailure
    if ($null -ne $group) {
        Write-Host "Azure resource group exists: $AzureResourceGroup" -ForegroundColor Green
        return $group
    }

    if ($DryRun) {
        Write-Host "DRY RUN create Azure resource group: $AzureResourceGroup" -ForegroundColor Yellow
        return [pscustomobject]@{ id = "/subscriptions/$($script:AzureContext.SubscriptionId)/resourceGroups/$AzureResourceGroup"; location = $AzureLocation; name = $AzureResourceGroup }
    }

    $group = Invoke-AzJson -Arguments @(
        "group", "create",
        "--name", $AzureResourceGroup,
        "--location", $AzureLocation,
        "--output", "json"
    )
    Write-Host "Created Azure resource group: $AzureResourceGroup" -ForegroundColor Green
    return $group
}

function Ensure-KeyVault {
    param([string]$Location)

    $vault = Invoke-AzJson -Arguments @("keyvault", "show", "--name", $KeyVaultName, "--output", "json") -AllowFailure
    if ($null -ne $vault) {
        Write-Host "Key Vault exists: $KeyVaultName" -ForegroundColor Green
        return $vault
    }

    if ($DryRun) {
        Write-Host "DRY RUN create Key Vault: $KeyVaultName" -ForegroundColor Yellow
        return [pscustomobject]@{ id = "/subscriptions/$($script:AzureContext.SubscriptionId)/resourceGroups/$AzureResourceGroup/providers/Microsoft.KeyVault/vaults/$KeyVaultName"; name = $KeyVaultName }
    }

    $vault = Invoke-AzJson -Arguments @(
        "keyvault", "create",
        "--name", $KeyVaultName,
        "--resource-group", $AzureResourceGroup,
        "--location", $Location,
        "--enable-rbac-authorization", "true",
        "--enable-purge-protection", "true",
        "--retention-days", "90",
        "--output", "json"
    )
    Write-Host "Created Key Vault: $KeyVaultName" -ForegroundColor Green
    return $vault
}

function Ensure-UserAssignedIdentity {
    param([string]$Name, [string]$Location)

    $identity = Invoke-AzJson -Arguments @(
        "identity", "show",
        "--name", $Name,
        "--resource-group", $AzureResourceGroup,
        "--output", "json"
    ) -AllowFailure
    if ($null -ne $identity) {
        Write-Host "Managed identity exists: $Name" -ForegroundColor Green
        return $identity
    }

    if ($DryRun) {
        Write-Host "DRY RUN create managed identity: $Name" -ForegroundColor Yellow
        return [pscustomobject]@{
            clientId = "00000000-0000-0000-0000-000000000000"
            principalId = "00000000-0000-0000-0000-000000000000"
            name = $Name
        }
    }

    $identity = Invoke-AzJson -Arguments @(
        "identity", "create",
        "--name", $Name,
        "--resource-group", $AzureResourceGroup,
        "--location", $Location,
        "--output", "json"
    )
    Write-Host "Created managed identity: $Name" -ForegroundColor Green
    return $identity
}

function Ensure-RoleAssignment {
    param(
        [string]$PrincipalId,
        [string]$PrincipalType = "ServicePrincipal",
        [string]$Role,
        [string]$Scope
    )

    if ([string]::IsNullOrWhiteSpace($Scope)) {
        throw "Role assignment scope is required for role '$Role'."
    }

    if ($DryRun) {
        Write-Host "DRY RUN assign role '$Role' on '$Scope' to '$PrincipalId'" -ForegroundColor Yellow
        return
    }

    $existing = Invoke-AzJson -Arguments @(
        "role", "assignment", "list",
        "--assignee-object-id", $PrincipalId,
        "--scope", $Scope,
        "--role", $Role,
        "--fill-principal-name", "false",
        "--output", "json"
    )
    if (@($existing).Count -gt 0) {
        Write-Host "Role assignment exists: $Role on $Scope" -ForegroundColor Green
        return
    }

    Invoke-AzJson -Arguments @(
        "role", "assignment", "create",
        "--assignee-object-id", $PrincipalId,
        "--assignee-principal-type", $PrincipalType,
        "--role", $Role,
        "--scope", $Scope,
        "--output", "json"
    ) | Out-Null
    Write-Host "Assigned role '$Role' on '$Scope'" -ForegroundColor Green
}

function Ensure-CurrentUserKeyVaultAdmin {
    param([string]$VaultId)

    $userId = (& az ad signed-in-user show --query id --output tsv 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($userId)) {
        Write-Warning "Could not resolve the signed-in user object id. Assign Key Vault Administrator on '$KeyVaultName' manually if needed."
        return
    }
    Ensure-RoleAssignment -PrincipalId $userId.Trim() -PrincipalType "User" -Role "Key Vault Administrator" -Scope $VaultId
}

function Ensure-KeyVaultBootstrapSecret {
    if ($DryRun) {
        Write-Host "DRY RUN create Key Vault bootstrap secret: $KeyVaultBootstrapSecretName" -ForegroundColor Yellow
        return
    }

    $existing = Invoke-AzJson -Arguments @(
        "keyvault", "secret", "show",
        "--vault-name", $KeyVaultName,
        "--name", $KeyVaultBootstrapSecretName,
        "--output", "json"
    ) -AllowFailure
    if ($null -ne $existing) {
        Write-Host "Key Vault bootstrap secret exists: $KeyVaultBootstrapSecretName" -ForegroundColor Green
        return
    }

    for ($attempt = 1; $attempt -le 6; $attempt++) {
        try {
            Invoke-AzJson -Arguments @(
                "keyvault", "secret", "set",
                "--vault-name", $KeyVaultName,
                "--name", $KeyVaultBootstrapSecretName,
                "--value", "remove-after-populating",
                "--output", "json"
            ) | Out-Null
            Write-Host "Created Key Vault bootstrap secret: $KeyVaultBootstrapSecretName" -ForegroundColor Green
            return
        }
        catch {
            if ($attempt -eq 6) {
                throw
            }
            Write-Warning "Waiting for Key Vault RBAC propagation before setting '$KeyVaultBootstrapSecretName'. Attempt $attempt of 6."
            Start-Sleep -Seconds 10
        }
    }
}

function Get-ServiceConnection {
    param([string]$Name)

    $json = & az devops service-endpoint list `
        --organization $OrganizationUrl `
        --project $Project `
        --query "[?name=='$Name']" `
        --output json
    $items = @($json | ConvertFrom-Json | Where-Object { $_ -and $_.name -eq $Name })
    if ($items.Count -eq 0) {
        return $null
    }
    return $items[0]
}

function Get-ServiceConnectionDetails {
    param([string]$Id)

    return Invoke-AzJson -Arguments @(
        "devops", "service-endpoint", "show",
        "--organization", $OrganizationUrl,
        "--project", $Project,
        "--id", $Id,
        "--output", "json"
    )
}

function Ensure-FederatedCredential {
    param(
        [string]$IdentityName,
        [string]$CredentialName,
        [string]$Issuer,
        [string]$Subject
    )

    if ($DryRun) {
        Write-Host "DRY RUN create federated credential: $CredentialName" -ForegroundColor Yellow
        return
    }

    $existing = Invoke-AzJson -Arguments @(
        "identity", "federated-credential", "list",
        "--identity-name", $IdentityName,
        "--resource-group", $AzureResourceGroup,
        "--output", "json"
    )
    $match = @($existing | Where-Object { $_.name -eq $CredentialName })
    if ($match.Count -gt 0) {
        Write-Host "Federated credential exists: $CredentialName" -ForegroundColor Green
        return
    }

    Invoke-AzJson -Arguments @(
        "identity", "federated-credential", "create",
        "--name", $CredentialName,
        "--identity-name", $IdentityName,
        "--resource-group", $AzureResourceGroup,
        "--issuer", $Issuer,
        "--subject", $Subject,
        "--audiences", "api://AzureADTokenExchange",
        "--output", "json"
    ) | Out-Null
    Write-Host "Created federated credential: $CredentialName" -ForegroundColor Green
}

function Ensure-WorkloadIdentityServiceConnection {
    param(
        [string]$Name,
        [string]$IdentityName,
        [hashtable[]]$RoleAssignments
    )

    $location = $script:AzureResourceGroupInfo.location
    if ([string]::IsNullOrWhiteSpace($location)) {
        $location = $AzureLocation
    }
    $identity = Ensure-UserAssignedIdentity -Name $IdentityName -Location $location
    $endpoint = Get-ServiceConnection -Name $Name

    if ($null -eq $endpoint) {
        if ($DryRun) {
            Write-Host "DRY RUN create workload identity service connection: $Name" -ForegroundColor Yellow
            $endpoint = [pscustomobject]@{
                id = "00000000-0000-0000-0000-000000000000"
                authorization = [pscustomobject]@{
                    parameters = [pscustomobject]@{
                        workloadIdentityFederationIssuer = "https://login.microsoftonline.com/$($script:AzureContext.TenantId)/v2.0"
                        workloadIdentityFederationSubject = "sc://rdprokes/$Project/$Name"
                    }
                }
            }
        }
        else {
            $body = @{
                data = @{
                    subscriptionId = $script:AzureContext.SubscriptionId
                    subscriptionName = $script:AzureContext.SubscriptionName
                    environment = "AzureCloud"
                    scopeLevel = "Subscription"
                    creationMode = "Manual"
                }
                name = $Name
                type = "AzureRM"
                url = "https://management.azure.com/"
                authorization = @{
                    parameters = @{
                        tenantid = $script:AzureContext.TenantId
                        serviceprincipalid = $identity.clientId
                    }
                    scheme = "WorkloadIdentityFederation"
                }
                isShared = $false
                isReady = $true
                serviceEndpointProjectReferences = @(
                    @{
                        projectReference = @{
                            id = $script:AdoProject.id
                            name = $Project
                        }
                        name = $Name
                    }
                )
            }
            $tempPath = Join-Path ([System.IO.Path]::GetTempPath()) ("ado-service-connection-{0}.json" -f ([System.Guid]::NewGuid()))
            $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
            [System.IO.File]::WriteAllText($tempPath, ($body | ConvertTo-Json -Depth 20), $utf8NoBom)
            try {
                $endpoint = Invoke-AzJson -Arguments @(
                    "devops", "service-endpoint", "create",
                    "--organization", $OrganizationUrl,
                    "--project", $Project,
                    "--service-endpoint-configuration", $tempPath,
                    "--output", "json"
                )
            }
            finally {
                if (Test-Path -LiteralPath $tempPath) {
                    Remove-Item -LiteralPath $tempPath -Force
                }
            }
            Write-Host "Created workload identity service connection: $Name" -ForegroundColor Green
        }
    }
    else {
        Write-Host "Service connection exists: $Name" -ForegroundColor Green
        $endpoint = Get-ServiceConnectionDetails -Id $endpoint.id
    }

    if ($AuthorizeServiceConnectionsForAllPipelines -and -not $DryRun) {
        & az devops service-endpoint update `
            --organization $OrganizationUrl `
            --project $Project `
            --id $endpoint.id `
            --enable-for-all true `
            --output none
    }

    $parameters = $endpoint.authorization.parameters
    $issuer = $parameters.workloadIdentityFederationIssuer
    $subject = $parameters.workloadIdentityFederationSubject
    if ([string]::IsNullOrWhiteSpace($issuer) -or [string]::IsNullOrWhiteSpace($subject)) {
        throw "Service connection '$Name' did not return workload identity federation issuer/subject."
    }

    $credentialName = "fic-" + ($Name -replace "[^A-Za-z0-9-]", "-")
    Ensure-FederatedCredential -IdentityName $IdentityName -CredentialName $credentialName -Issuer $issuer -Subject $subject

    foreach ($assignment in $RoleAssignments) {
        Ensure-RoleAssignment -PrincipalId $identity.principalId -Role $assignment.Role -Scope $assignment.Scope
    }

    return $endpoint
}

function Ensure-Feed {
    $feeds = Invoke-Ado -Area "packaging" -Resource "feeds" -RouteParameters @{ project = $Project }
    $existing = @($feeds.value | Where-Object { $_.name -eq $FeedName } | Select-Object -First 1)
    if ($existing.Count -gt 0) {
        Write-Host "Feed exists: $FeedName" -ForegroundColor Green
        return
    }

    $body = @{
        name = $FeedName
        description = "Internal Asset Allocation packages for Azure DevOps migration."
        hideDeletedPackageVersions = $true
        upstreamEnabled = $true
        upstreamSources = @(
            @{
                name = "npmjs"
                location = "https://registry.npmjs.org/"
                protocol = "npm"
                upstreamSourceType = "public"
            },
            @{
                name = "pypi"
                location = "https://pypi.org/"
                protocol = "PyPI"
                upstreamSourceType = "public"
            }
        )
    }
    Invoke-Ado -Area "packaging" -Resource "feeds" -RouteParameters @{ project = $Project } -Method "POST" -Body $body | Out-Null
    Write-Host "Created feed: $FeedName" -ForegroundColor Green
}

function Ensure-Environment {
    param([string]$Name)

    $environments = Invoke-Ado -Area "distributedtask" -Resource "environments" -RouteParameters @{ project = $Project }
    $existing = @($environments.value | Where-Object { $_.name -eq $Name } | Select-Object -First 1)
    if ($existing.Count -gt 0) {
        Write-Host "Environment exists: $Name" -ForegroundColor Green
        return
    }

    $body = @{
        name = $Name
        description = "Created by asset-allocation Azure DevOps bootstrap. Configure approvals, branch control, and exclusive lock before production use."
    }
    Invoke-Ado -Area "distributedtask" -Resource "environments" -RouteParameters @{ project = $Project } -Method "POST" -Body $body | Out-Null
    Write-Host "Created environment: $Name" -ForegroundColor Green
}

function Ensure-VariableGroup {
    param(
        [string]$Name,
        [switch]$KeyVaultBacked,
        [string]$ServiceConnectionId = $KeyVaultServiceConnectionId
    )

    $existingJson = & az pipelines variable-group list `
        --organization $OrganizationUrl `
        --project $Project `
        --query "[?name=='$Name']" `
        --output json
    $existingItems = @($existingJson | ConvertFrom-Json)
    $existing = @($existingItems | Where-Object { $_ -and $_.name -eq $Name })
    if ($existing.Count -gt 0) {
        Write-Host "Variable group exists: $Name" -ForegroundColor Green
        return
    }

    if ($KeyVaultBacked) {
        if ([string]::IsNullOrWhiteSpace($ServiceConnectionId)) {
            Write-Warning "Skipping Key Vault-backed variable group '$Name' because no Key Vault service connection id was supplied or provisioned."
            return
        }
        $keyVaultVariables = @{}
        $keyVaultVariables[$KeyVaultBootstrapSecretName] = @{
            enabled = $true
            isSecret = $true
            value = $null
        }
        $body = @{
            type = "AzureKeyVault"
            name = $Name
            description = "Key Vault-backed group for Asset Allocation prod secrets."
            variables = $keyVaultVariables
            providerData = @{
                serviceEndpointId = $ServiceConnectionId
                vault = $KeyVaultName
                lastRefreshedOn = (Get-Date).ToUniversalTime().ToString("o")
            }
            variableGroupProjectReferences = @(
                @{
                    name = $Name
                    description = "Key Vault-backed group for Asset Allocation prod secrets."
                    projectReference = @{
                        id = $script:AdoProject.id
                        name = $Project
                    }
                }
            )
        }
        Invoke-Ado -Area "distributedtask" -Resource "variablegroups" -RouteParameters @{ project = $Project } -Method "POST" -Body $body -ApiVersion "7.1-preview" | Out-Null
        Write-Host "Created Key Vault-backed variable group: $Name" -ForegroundColor Green
        return
    }

    if ($DryRun) {
        Write-Host "DRY RUN create variable group: $Name" -ForegroundColor Yellow
        return
    }
    & az pipelines variable-group create `
        --organization $OrganizationUrl `
        --project $Project `
        --name $Name `
        --description "Asset Allocation Azure DevOps migration group. Populate required values before enabling pipelines." `
        --variables "__bootstrap_placeholder=remove-after-populating" `
        --authorize false `
        --output none
    Write-Host "Created variable group: $Name" -ForegroundColor Green
}

function Test-ServiceConnection {
    param([string]$Name)

    $item = Get-ServiceConnection -Name $Name
    if ($null -eq $item) {
        Write-Warning "Missing service connection '$Name'. Create it as workload identity federation and authorize only the pipelines that need it."
        return $null
    }
    Write-Host "Service connection exists: $Name" -ForegroundColor Green
    return $item
}

function Ensure-Pipeline {
    param([string]$Repo, [string]$Name, [string]$YamlPath)

    $existingJson = & az pipelines list `
        --organization $OrganizationUrl `
        --project $Project `
        --query "[?name=='$Name']" `
        --output json
    $existingItems = @($existingJson | ConvertFrom-Json)
    $existing = @($existingItems | Where-Object { $_ -and $_.name -eq $Name })
    if ($existing.Count -gt 0) {
        Write-Host "Pipeline exists: $Name" -ForegroundColor Green
        return
    }

    if ($DryRun) {
        Write-Host "DRY RUN create pipeline: $Name ($Repo $YamlPath)" -ForegroundColor Yellow
        return
    }
    & az pipelines create `
        --organization $OrganizationUrl `
        --project $Project `
        --name $Name `
        --repository $Repo `
        --repository-type tfsgit `
        --branch main `
        --yml-path $YamlPath `
        --skip-first-run true `
        --output none
    Write-Host "Created pipeline: $Name" -ForegroundColor Green
}

Assert-Command -Name "az"

$script:AzureContext = Get-AzureContext
$script:AdoProject = Get-AdoProjectInfo
$script:ProvisionedServiceConnectionIds = @{}

Ensure-Feed

foreach ($name in @(
        "prod-package-release",
        "prod-acr-release",
        "prod-infra",
        "prod-control-plane",
        "prod-jobs",
        "prod-ui",
        "prod-rollback"
    )) {
    Ensure-Environment -Name $name
}

foreach ($name in @(
        "vg-aa-prod-shared",
        "vg-aa-prod-control-plane",
        "vg-aa-prod-jobs",
        "vg-aa-prod-ui",
        "vg-aa-packaging"
    )) {
    Ensure-VariableGroup -Name $name
}

if ($ProvisionAzureResources) {
    $script:AzureResourceGroupInfo = Ensure-AzureResourceGroup
    $effectiveLocation = if ([string]::IsNullOrWhiteSpace($script:AzureResourceGroupInfo.location)) { $AzureLocation } else { $script:AzureResourceGroupInfo.location }
    $script:KeyVaultInfo = Ensure-KeyVault -Location $effectiveLocation
    Ensure-CurrentUserKeyVaultAdmin -VaultId $script:KeyVaultInfo.id
    Ensure-KeyVaultBootstrapSecret

    $resourceGroupScope = $script:AzureResourceGroupInfo.id
    $subscriptionScope = "/subscriptions/$($script:AzureContext.SubscriptionId)"
    $vaultScope = $script:KeyVaultInfo.id
    $acr = Invoke-AzJson -Arguments @(
        "acr", "show",
        "--name", $AcrName,
        "--resource-group", $AzureResourceGroup,
        "--output", "json"
    ) -AllowFailure
    if ($null -eq $acr) {
        throw "ACR '$AcrName' was not found in resource group '$AzureResourceGroup'. Create the registry or pass -AcrName with the existing production registry name."
    }

    $serviceConnections = @(
        @{
            Name = "sc-asset-allocation-prod-acr-push"
            IdentityName = "id-aa-prod-acr-push"
            RoleAssignments = @(
                @{ Role = "AcrPush"; Scope = $acr.id },
                @{ Role = "Reader"; Scope = $resourceGroupScope }
            )
        },
        @{
            Name = "sc-asset-allocation-prod-deploy"
            IdentityName = "id-aa-prod-deploy"
            RoleAssignments = @(
                @{ Role = "Contributor"; Scope = $resourceGroupScope },
                @{ Role = "Key Vault Secrets User"; Scope = $vaultScope }
            )
        },
        @{
            Name = "sc-asset-allocation-prod-infra"
            IdentityName = "id-aa-prod-infra"
            RoleAssignments = @(
                @{ Role = "Contributor"; Scope = $subscriptionScope }
            )
        },
        @{
            Name = "sc-asset-allocation-package-publish"
            IdentityName = "id-aa-package-publish"
            RoleAssignments = @(
                @{ Role = "Reader"; Scope = $resourceGroupScope },
                @{ Role = "Key Vault Secrets User"; Scope = $vaultScope }
            )
        }
    )

    foreach ($connection in $serviceConnections) {
        $endpoint = Ensure-WorkloadIdentityServiceConnection `
            -Name $connection.Name `
            -IdentityName $connection.IdentityName `
            -RoleAssignments $connection.RoleAssignments
        $script:ProvisionedServiceConnectionIds[$connection.Name] = $endpoint.id
    }
}

$keyVaultVariableGroups = @(
    @{ Name = "vg-aa-prod-secrets-runtime"; ServiceConnectionName = "sc-asset-allocation-prod-deploy" },
    @{ Name = "vg-aa-prod-secrets-packaging"; ServiceConnectionName = "sc-asset-allocation-package-publish" },
    @{ Name = "vg-aa-prod-secrets-crossrepo"; ServiceConnectionName = "sc-asset-allocation-package-publish" }
)

foreach ($group in $keyVaultVariableGroups) {
    $serviceConnectionId = $KeyVaultServiceConnectionId
    if ([string]::IsNullOrWhiteSpace($serviceConnectionId) -and $script:ProvisionedServiceConnectionIds.ContainsKey($group.ServiceConnectionName)) {
        $serviceConnectionId = $script:ProvisionedServiceConnectionIds[$group.ServiceConnectionName]
    }
    if ([string]::IsNullOrWhiteSpace($serviceConnectionId)) {
        $existingServiceConnection = Test-ServiceConnection -Name $group.ServiceConnectionName
        if ($null -ne $existingServiceConnection) {
            $serviceConnectionId = $existingServiceConnection.id
        }
    }
    Ensure-VariableGroup -Name $group.Name -KeyVaultBacked -ServiceConnectionId $serviceConnectionId
}

foreach ($name in @(
        "sc-asset-allocation-prod-acr-push",
        "sc-asset-allocation-prod-deploy",
        "sc-asset-allocation-prod-infra",
        "sc-asset-allocation-package-publish"
    )) {
    Test-ServiceConnection -Name $name | Out-Null
}

if ($CreatePipelines) {
    $pipelines = @(
        @{ Repo = "asset-allocation-contracts"; Name = "asset-allocation-contracts-ci"; Path = "azure-pipelines/ci.yml" },
        @{ Repo = "asset-allocation-contracts"; Name = "asset-allocation-contracts-release"; Path = "azure-pipelines/release.yml" },
        @{ Repo = "asset-allocation-contracts"; Name = "asset-allocation-contracts-security"; Path = "azure-pipelines/security.yml" },
        @{ Repo = "asset-allocation-runtime-common"; Name = "asset-allocation-runtime-common-ci"; Path = "azure-pipelines/ci.yml" },
        @{ Repo = "asset-allocation-runtime-common"; Name = "asset-allocation-runtime-common-release"; Path = "azure-pipelines/release.yml" },
        @{ Repo = "asset-allocation-runtime-common"; Name = "asset-allocation-runtime-common-security"; Path = "azure-pipelines/security.yml" },
        @{ Repo = "asset-allocation-control-plane"; Name = "asset-allocation-control-plane-ci"; Path = "azure-pipelines/ci.yml" },
        @{ Repo = "asset-allocation-control-plane"; Name = "asset-allocation-control-plane-release"; Path = "azure-pipelines/release.yml" },
        @{ Repo = "asset-allocation-control-plane"; Name = "asset-allocation-control-plane-deploy-prod"; Path = "azure-pipelines/deploy-prod.yml" },
        @{ Repo = "asset-allocation-control-plane"; Name = "asset-allocation-control-plane-infra-shared-prod"; Path = "azure-pipelines/infra-shared-prod.yml" },
        @{ Repo = "asset-allocation-control-plane"; Name = "asset-allocation-control-plane-security"; Path = "azure-pipelines/security.yml" },
        @{ Repo = "asset-allocation-jobs"; Name = "asset-allocation-jobs-quality"; Path = "azure-pipelines/quality.yml" },
        @{ Repo = "asset-allocation-jobs"; Name = "asset-allocation-jobs-release"; Path = "azure-pipelines/release.yml" },
        @{ Repo = "asset-allocation-jobs"; Name = "asset-allocation-jobs-deploy-prod"; Path = "azure-pipelines/deploy-prod.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-ci"; Path = "azure-pipelines/ci.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-contracts-compat"; Path = "azure-pipelines/contracts-compat.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-release"; Path = "azure-pipelines/release.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-deploy-prod"; Path = "azure-pipelines/deploy-prod.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-rollback-prod"; Path = "azure-pipelines/rollback-prod.yml" },
        @{ Repo = "asset-allocation-ui"; Name = "asset-allocation-ui-security"; Path = "azure-pipelines/security.yml" }
    )
    foreach ($pipeline in $pipelines) {
        Ensure-Pipeline -Repo $pipeline.Repo -Name $pipeline.Name -YamlPath $pipeline.Path
    }
}

Write-Host ""
Write-Host "Next: run scripts/azure-devops/finalize-migration-cutover.ps1 to sync local env values, populate Key Vault-backed groups, authorize protected resources, and configure environment checks plus branch policies." -ForegroundColor Cyan
