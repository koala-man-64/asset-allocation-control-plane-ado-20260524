param(
    [string]$OrganizationUrl = "https://dev.azure.com/rdprokes",
    [string]$Project = "AdaptiveAssetAllocation",
    [string]$ProjectsPath = "$HOME\Projects",
    [string]$FeedName = "asset-allocation-packages",
    [string]$KeyVaultName = "kv-aa-prod-rdprokes",
    [string]$KeyVaultBootstrapSecretName = "bootstrap-placeholder",
    [string]$SystemStatusAzureDevOpsPatSecretName = "SYSTEM-STATUS-AZURE-DEVOPS-PAT",
    [string]$BootstrapScriptPath = (Join-Path $PSScriptRoot "bootstrap-project.ps1"),
    [switch]$ProvisionAzureResources,
    [switch]$CreatePipelines,
    [switch]$SkipBootstrap,
    [switch]$IgnoreUndocumentedKeys,
    [switch]$SkipEnvSync,
    [switch]$SkipPipelineAuthorizations,
    [switch]$SkipEnvironmentChecks,
    [switch]$SkipBranchPolicies,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$script:AdoProject = $null
$script:PipelineByName = @{}
$script:RepoByName = @{}
$script:VariableGroupByName = @{}
$script:ServiceConnectionByName = @{}
$script:EnvironmentByName = @{}
$script:SecretGroupSelections = @{}
$script:KeyVaultSecretValuesByName = @{}
$script:KeyVaultSecretSourcesByName = @{}

$UiBreakGlassVariableNames = @(
    "UI_BREAK_GLASS_PASSWORD_ROLES",
    "UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS",
    "UI_BREAK_GLASS_PASSWORD_EXPIRES_AT"
)

$PlainVariableGroups = @(
    "vg-aa-prod-shared",
    "vg-aa-prod-control-plane",
    "vg-aa-prod-jobs",
    "vg-aa-prod-ui",
    "vg-aa-packaging"
)

$KeyVaultVariableGroups = @(
    @{ Name = "vg-aa-prod-secrets-runtime"; ServiceConnectionName = "sc-asset-allocation-prod-deploy" },
    @{ Name = "vg-aa-prod-secrets-packaging"; ServiceConnectionName = "sc-asset-allocation-package-publish" },
    @{ Name = "vg-aa-prod-secrets-crossrepo"; ServiceConnectionName = "sc-asset-allocation-package-publish" }
)

$EnvironmentNames = @(
    "prod-package-release",
    "prod-acr-release",
    "prod-infra",
    "prod-control-plane",
    "prod-jobs",
    "prod-ui",
    "prod-rollback"
)

$RepoSpecs = @(
    @{
        Repo = "asset-allocation-contracts"
        EnvFiles = @(".env.web", ".env.github", ".env")
        VariableGroup = "vg-aa-packaging"
        SecretGroups = @("vg-aa-prod-secrets-packaging", "vg-aa-prod-secrets-crossrepo")
        BuildPolicyPipeline = "asset-allocation-contracts-ci"
        SecurityPolicyPipeline = "asset-allocation-contracts-security"
    },
    @{
        Repo = "asset-allocation-runtime-common"
        EnvFiles = @(".env.github", ".env.web", ".env")
        VariableGroup = "vg-aa-packaging"
        SecretGroups = @("vg-aa-prod-secrets-packaging", "vg-aa-prod-secrets-crossrepo")
        BuildPolicyPipeline = "asset-allocation-runtime-common-ci"
        SecurityPolicyPipeline = "asset-allocation-runtime-common-security"
    },
    @{
        Repo = "asset-allocation-control-plane"
        EnvFiles = @(".env.web", ".env")
        VariableGroup = "vg-aa-prod-control-plane"
        SecretGroups = @("vg-aa-prod-secrets-runtime")
        BuildPolicyPipeline = "asset-allocation-control-plane-ci"
        SecurityPolicyPipeline = "asset-allocation-control-plane-security"
    },
    @{
        Repo = "asset-allocation-jobs"
        EnvFiles = @(".env.web", ".env")
        VariableGroup = "vg-aa-prod-jobs"
        SecretGroups = @("vg-aa-prod-secrets-runtime")
        BuildPolicyPipeline = "asset-allocation-jobs-quality"
    },
    @{
        Repo = "asset-allocation-ui"
        EnvFiles = @(".env.web", ".env")
        VariableGroup = "vg-aa-prod-ui"
        SecretGroups = @("vg-aa-prod-secrets-runtime")
        BuildPolicyPipeline = "asset-allocation-ui-ci"
        SecurityPolicyPipeline = "asset-allocation-ui-security"
    }
)

$PipelineAuthorizations = @(
    @{
        ResourceType = "endpoint"
        ResourceName = "sc-asset-allocation-prod-acr-push"
        PipelineNames = @(
            "asset-allocation-control-plane-release",
            "asset-allocation-jobs-release",
            "asset-allocation-ui-release"
        )
    },
    @{
        ResourceType = "endpoint"
        ResourceName = "sc-asset-allocation-prod-deploy"
        PipelineNames = @(
            "asset-allocation-control-plane-deploy-prod",
            "asset-allocation-jobs-deploy-prod",
            "asset-allocation-ui-deploy-prod",
            "asset-allocation-ui-rollback-prod"
        )
    },
    @{
        ResourceType = "endpoint"
        ResourceName = "sc-asset-allocation-prod-infra"
        PipelineNames = @("asset-allocation-control-plane-infra-shared-prod")
    },
    @{
        ResourceType = "endpoint"
        ResourceName = "sc-asset-allocation-package-publish"
        PipelineNames = @(
            "asset-allocation-contracts-release",
            "asset-allocation-runtime-common-release"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-shared"
        PipelineNames = @(
            "asset-allocation-contracts-ci",
            "asset-allocation-contracts-release",
            "asset-allocation-contracts-security",
            "asset-allocation-runtime-common-ci",
            "asset-allocation-runtime-common-release",
            "asset-allocation-runtime-common-security",
            "asset-allocation-control-plane-ci",
            "asset-allocation-control-plane-release",
            "asset-allocation-control-plane-deploy-prod",
            "asset-allocation-control-plane-infra-shared-prod",
            "asset-allocation-control-plane-security",
            "asset-allocation-jobs-quality",
            "asset-allocation-jobs-release",
            "asset-allocation-jobs-deploy-prod",
            "asset-allocation-ui-ci",
            "asset-allocation-ui-contracts-compat",
            "asset-allocation-ui-release",
            "asset-allocation-ui-deploy-prod",
            "asset-allocation-ui-rollback-prod",
            "asset-allocation-ui-security"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-packaging"
        PipelineNames = @(
            "asset-allocation-contracts-ci",
            "asset-allocation-contracts-release",
            "asset-allocation-contracts-security",
            "asset-allocation-runtime-common-ci",
            "asset-allocation-runtime-common-release",
            "asset-allocation-runtime-common-security"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-control-plane"
        PipelineNames = @(
            "asset-allocation-control-plane-ci",
            "asset-allocation-control-plane-release",
            "asset-allocation-control-plane-deploy-prod",
            "asset-allocation-control-plane-infra-shared-prod",
            "asset-allocation-control-plane-security"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-jobs"
        PipelineNames = @(
            "asset-allocation-jobs-quality",
            "asset-allocation-jobs-release",
            "asset-allocation-jobs-deploy-prod"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-ui"
        PipelineNames = @(
            "asset-allocation-ui-ci",
            "asset-allocation-ui-contracts-compat",
            "asset-allocation-ui-release",
            "asset-allocation-ui-deploy-prod",
            "asset-allocation-ui-rollback-prod",
            "asset-allocation-ui-security"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-secrets-runtime"
        PipelineNames = @(
            "asset-allocation-control-plane-release",
            "asset-allocation-control-plane-deploy-prod",
            "asset-allocation-jobs-release",
            "asset-allocation-jobs-deploy-prod",
            "asset-allocation-ui-release",
            "asset-allocation-ui-deploy-prod",
            "asset-allocation-ui-rollback-prod"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-secrets-packaging"
        PipelineNames = @(
            "asset-allocation-contracts-release",
            "asset-allocation-runtime-common-release"
        )
    },
    @{
        ResourceType = "variablegroup"
        ResourceName = "vg-aa-prod-secrets-crossrepo"
        PipelineNames = @(
            "asset-allocation-contracts-release",
            "asset-allocation-runtime-common-release",
            "asset-allocation-ui-contracts-compat",
            "asset-allocation-jobs-quality"
        )
    }
)

$EnvironmentPipelineAuthorizations = @{
    "prod-package-release" = @(
        "asset-allocation-contracts-release",
        "asset-allocation-runtime-common-release"
    )
    "prod-acr-release" = @(
        "asset-allocation-control-plane-release",
        "asset-allocation-jobs-release",
        "asset-allocation-ui-release"
    )
    "prod-infra" = @("asset-allocation-control-plane-infra-shared-prod")
    "prod-control-plane" = @("asset-allocation-control-plane-deploy-prod")
    "prod-jobs" = @("asset-allocation-jobs-deploy-prod")
    "prod-ui" = @("asset-allocation-ui-deploy-prod")
    "prod-rollback" = @("asset-allocation-ui-rollback-prod")
}

$PolicyTypeIds = @{
    MinimumReviewers = "fa4e907d-c16b-4a4c-9dfa-4906e5d171dd"
    BuildValidation = "0609b952-1397-4640-95ec-e00a01b2c241"
    CommentResolution = "c6a1889d-b943-4856-b76f-9e46bb6b0df2"
    MergeTypes = "fa4e907d-c16b-4a4c-9dfa-4916e5d171ab"
}

function Assert-Command {
    param([string]$Name)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "$Name is required on PATH."
    }
}

function ConvertTo-List {
    param([AllowNull()][object]$Value)
    if ($null -eq $Value) { return @() }
    if ($Value.PSObject.Properties.Name -contains "value") { return @($Value.value) }
    return @($Value)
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
        $stderr = if (Test-Path -LiteralPath $errPath) { Get-Content -LiteralPath $errPath -Raw -ErrorAction SilentlyContinue } else { "" }
        $text = ($output | Out-String).Trim()
        if ($exitCode -ne 0) {
            if ($AllowFailure) { return $null }
            throw ("az {0} failed: {1} {2}" -f ($Arguments -join " "), $text, $stderr)
        }
        if ([string]::IsNullOrWhiteSpace($text)) { return $null }
        return ($text | ConvertFrom-Json)
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        if (Test-Path -LiteralPath $errPath) { Remove-Item -LiteralPath $errPath -Force }
    }
}

function Invoke-Ado {
    param(
        [string]$Area,
        [string]$Resource,
        [hashtable]$RouteParameters = @{},
        [hashtable]$QueryParameters = @{},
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

    if ($QueryParameters.Count -gt 0) {
        $args += "--query-parameters"
        foreach ($entry in $QueryParameters.GetEnumerator()) {
            $args += ("{0}={1}" -f $entry.Key, $entry.Value)
        }
    }

    $tempPath = $null
    if ($null -ne $Body) {
        $tempPath = Join-Path ([System.IO.Path]::GetTempPath()) ("ado-body-{0}.json" -f ([System.Guid]::NewGuid()))
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($tempPath, ($Body | ConvertTo-Json -Depth 50), $utf8NoBom)
        $args += @("--in-file", $tempPath)
    }

    try {
        if ($DryRun -and $Method -ne "GET") {
            Write-Host ("DRY RUN az {0}" -f ($args -join " ")) -ForegroundColor Yellow
            return $null
        }
        return Invoke-AzJson -Arguments $args
    }
    finally {
        if ($tempPath -and (Test-Path -LiteralPath $tempPath)) {
            Remove-Item -LiteralPath $tempPath -Force
        }
    }
}

function Get-ProjectInfo {
    if ($null -eq $script:AdoProject) {
        $script:AdoProject = Invoke-AzJson -Arguments @(
            "devops", "project", "show",
            "--organization", $OrganizationUrl,
            "--project", $Project,
            "--output", "json"
        )
    }
    return $script:AdoProject
}

function Refresh-AdoInventory {
    $script:PipelineByName = @{}
    foreach ($pipeline in (ConvertTo-List (Invoke-AzJson -Arguments @("pipelines", "list", "--organization", $OrganizationUrl, "--project", $Project, "--output", "json")))) {
        if ($pipeline.name) { $script:PipelineByName[$pipeline.name] = $pipeline }
    }

    $script:RepoByName = @{}
    foreach ($repo in (ConvertTo-List (Invoke-AzJson -Arguments @("repos", "list", "--organization", $OrganizationUrl, "--project", $Project, "--output", "json")))) {
        if ($repo.name) { $script:RepoByName[$repo.name] = $repo }
    }

    $script:VariableGroupByName = @{}
    foreach ($group in (ConvertTo-List (Invoke-AzJson -Arguments @("pipelines", "variable-group", "list", "--organization", $OrganizationUrl, "--project", $Project, "--output", "json")))) {
        if ($group.name) { $script:VariableGroupByName[$group.name] = $group }
    }

    $script:ServiceConnectionByName = @{}
    $endpoints = Invoke-Ado -Area "distributedtask" -Resource "serviceendpoints" -RouteParameters @{ project = $Project }
    foreach ($endpoint in (ConvertTo-List $endpoints)) {
        if ($endpoint.name) { $script:ServiceConnectionByName[$endpoint.name] = $endpoint }
    }

    $script:EnvironmentByName = @{}
    $environments = Invoke-Ado -Area "distributedtask" -Resource "environments" -RouteParameters @{ project = $Project }
    foreach ($environment in (ConvertTo-List $environments)) {
        if ($environment.name) { $script:EnvironmentByName[$environment.name] = $environment }
    }
}

function Ensure-PlainVariableGroup {
    param([string]$Name)
    if ($script:VariableGroupByName.ContainsKey($Name)) {
        Write-Host "Variable group exists: $Name" -ForegroundColor Green
        return $script:VariableGroupByName[$Name]
    }
    if ($DryRun) {
        Write-Host "DRY RUN create variable group: $Name" -ForegroundColor Yellow
        return $null
    }
    Invoke-AzJson -Arguments @(
        "pipelines", "variable-group", "create",
        "--organization", $OrganizationUrl,
        "--project", $Project,
        "--name", $Name,
        "--description", "Asset Allocation Azure DevOps migration group. Managed by finalize-migration-cutover.ps1.",
        "--variables", "__bootstrap_placeholder=remove-after-populating",
        "--authorize", "false",
        "--output", "json"
    ) | Out-Null
    Write-Host "Created variable group: $Name" -ForegroundColor Green
    Refresh-AdoInventory
    return $script:VariableGroupByName[$Name]
}

function Get-ServiceConnectionId {
    param([string]$Name)
    if (-not $script:ServiceConnectionByName.ContainsKey($Name)) {
        throw "Service connection '$Name' was not found."
    }
    return $script:ServiceConnectionByName[$Name].id
}

function ConvertTo-HashTable {
    param([AllowNull()][object]$InputObject)
    $result = @{}
    if ($null -eq $InputObject) { return $result }
    foreach ($property in $InputObject.PSObject.Properties) {
        $result[$property.Name] = $property.Value
    }
    return $result
}

function Ensure-KeyVaultVariableGroup {
    param(
        [string]$Name,
        [string]$ServiceConnectionName,
        [string[]]$SecretNames
    )

    $serviceConnectionId = Get-ServiceConnectionId -Name $ServiceConnectionName
    $projectInfo = Get-ProjectInfo
    $variables = @{}
    $selected = @($SecretNames | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Sort-Object -Unique)
    if ($selected.Count -eq 0) {
        $selected = @($KeyVaultBootstrapSecretName)
    }
    foreach ($secretName in $selected) {
        $variables[$secretName] = @{
            enabled = $true
            isSecret = $true
            value = $null
        }
    }

    $body = @{
        type = "AzureKeyVault"
        name = $Name
        description = "Key Vault-backed group for Asset Allocation prod secrets. Managed by finalize-migration-cutover.ps1."
        variables = $variables
        providerData = @{
            serviceEndpointId = $serviceConnectionId
            vault = $KeyVaultName
            lastRefreshedOn = (Get-Date).ToUniversalTime().ToString("o")
        }
        variableGroupProjectReferences = @(
            @{
                name = $Name
                description = "Key Vault-backed group for Asset Allocation prod secrets. Managed by finalize-migration-cutover.ps1."
                projectReference = @{
                    id = $projectInfo.id
                    name = $Project
                }
            }
        )
    }

    if ($script:VariableGroupByName.ContainsKey($Name)) {
        $existing = $script:VariableGroupByName[$Name]
        $existingVariables = ConvertTo-HashTable -InputObject $existing.variables
        foreach ($variableName in $existingVariables.Keys) {
            if (-not $variables.ContainsKey($variableName)) {
                $variables[$variableName] = @{
                    enabled = $true
                    isSecret = $true
                    value = $null
                }
            }
        }
        $body.id = $existing.id
        Invoke-Ado -Area "distributedtask" -Resource "variablegroups" -RouteParameters @{ project = $Project; groupId = $existing.id } -Method "PUT" -Body $body -ApiVersion "7.1-preview" | Out-Null
        Write-Host ("Updated Key Vault-backed variable group: {0} ({1} selected secrets)" -f $Name, $variables.Count) -ForegroundColor Green
        return
    }

    Invoke-Ado -Area "distributedtask" -Resource "variablegroups" -RouteParameters @{ project = $Project } -Method "POST" -Body $body -ApiVersion "7.1-preview" | Out-Null
    Write-Host ("Created Key Vault-backed variable group: {0} ({1} selected secrets)" -f $Name, $variables.Count) -ForegroundColor Green
    Refresh-AdoInventory
}

function Parse-EnvFile {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) { return $map }
    foreach ($rawLine in (Get-Content -LiteralPath $Path)) {
        $line = $rawLine.Trim()
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith("#") -or $line -notmatch "^([^=]+)=(.*)$") { continue }
        $key = $matches[1].Trim()
        $value = Normalize-EnvValue -Key $key -Value $matches[2]
        $map[$key] = $value
    }
    return $map
}

function Normalize-EnvValue {
    param(
        [string]$Key,
        [AllowNull()][string]$Value
    )
    if ($null -eq $Value) { return "" }
    $candidate = $Value.Trim()
    if ($candidate -match '^(["'']?)\$\{([A-Z][A-Z0-9_]*)\}\1$') { return "" }
    if ($candidate.Length -ge 2) {
        $quote = $candidate.Substring(0, 1)
        if (($quote -eq '"' -or $quote -eq "'") -and $candidate.Substring($candidate.Length - 1, 1) -eq $quote) {
            $inner = $candidate.Substring(1, $candidate.Length - 2).Trim()
            if (-not [string]::IsNullOrWhiteSpace($inner) -and -not $inner.Contains("\n") -and -not $inner.StartsWith("{") -and -not $inner.StartsWith("[")) {
                return $inner
            }
        }
    }
    return $candidate
}

function Get-FirstExistingEnvPath {
    param([hashtable]$RepoSpec)
    $repoPath = Join-Path $ProjectsPath $RepoSpec.Repo
    foreach ($fileName in $RepoSpec.EnvFiles) {
        $path = Join-Path $repoPath $fileName
        if (Test-Path -LiteralPath $path) { return $path }
    }
    throw "No local env file found for '$($RepoSpec.Repo)' under '$repoPath'. Checked: $($RepoSpec.EnvFiles -join ', ')"
}

function Load-EnvContract {
    param([string]$Repo)
    $path = Join-Path (Join-Path $ProjectsPath $Repo) "docs\ops\env-contract.csv"
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Env contract not found for '$Repo' at $path"
    }
    $map = @{}
    foreach ($row in (Import-Csv -Path $path)) {
        $name = (($row.name | Out-String).Trim())
        if ($name) { $map[$name] = $row }
    }
    return $map
}

function Get-StorageClass {
    param([object]$ContractRow)
    $storage = ""
    if ($ContractRow.PSObject.Properties.Name -contains "ado_storage") {
        $storage = (($ContractRow.ado_storage | Out-String).Trim()).ToLowerInvariant()
    }
    if ([string]::IsNullOrWhiteSpace($storage) -and $ContractRow.PSObject.Properties.Name -contains "github_storage") {
        $githubStorage = (($ContractRow.github_storage | Out-String).Trim()).ToLowerInvariant()
        switch ($githubStorage) {
            "var" { $storage = "variable" }
            "variable" { $storage = "variable" }
            "secret" { $storage = "keyvault" }
            "keyvault" { $storage = "keyvault" }
            "feed" { $storage = "feed" }
            default { $storage = $githubStorage }
        }
    }
    return $storage
}

function ConvertTo-KeyVaultSecretName {
    param([string]$Name)
    $candidate = $Name.Trim().ToUpperInvariant() -replace "_", "-" -replace "[^A-Z0-9-]", "-"
    $candidate = $candidate.Trim("-")
    if ([string]::IsNullOrWhiteSpace($candidate)) {
        throw "Cannot convert empty variable name to Key Vault secret name."
    }
    if ($candidate.Length -gt 127) {
        $candidate = $candidate.Substring(0, 127).Trim("-")
    }
    return $candidate
}

function Get-ValueFingerprint {
    param([AllowNull()][string]$Value)
    if ($null -eq $Value) { $Value = "" }
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($Value)
    $hash = [System.Security.Cryptography.SHA256]::Create().ComputeHash($bytes)
    return [System.BitConverter]::ToString($hash).Replace("-", "").ToLowerInvariant()
}

function Set-AdoVariable {
    param(
        [string]$GroupName,
        [string]$Name,
        [string]$Value
    )

    $group = Ensure-PlainVariableGroup -Name $GroupName
    if ($null -eq $group -and $DryRun) { return }
    $groupId = $group.id
    if ($DryRun) {
        Write-Host "[DRY RUN] Would set Azure DevOps variable $GroupName/$Name=$Value" -ForegroundColor Yellow
        return
    }

    $common = @("--organization", $OrganizationUrl, "--project", $Project, "--group-id", $groupId, "--name", $Name)
    $update = Invoke-AzJson -Arguments (@("pipelines", "variable-group", "variable", "update") + $common + @("--value", $Value, "--output", "json")) -AllowFailure
    if ($null -ne $update) {
        Write-Host "Updated Azure DevOps variable: $GroupName/$Name" -ForegroundColor Green
        return
    }
    Invoke-AzJson -Arguments (@("pipelines", "variable-group", "variable", "create") + $common + @("--value", $Value, "--output", "json")) | Out-Null
    Write-Host "Created Azure DevOps variable: $GroupName/$Name" -ForegroundColor Green
}

function Remove-AdoVariable {
    param(
        [string]$GroupName,
        [string]$Name
    )

    $group = Ensure-PlainVariableGroup -Name $GroupName
    if ($null -eq $group -and $DryRun) {
        Write-Host "[DRY RUN] Would delete stale Azure DevOps variable $GroupName/$Name" -ForegroundColor Yellow
        return
    }
    $groupId = $group.id
    if ($DryRun) {
        Write-Host "[DRY RUN] Would delete stale Azure DevOps variable $GroupName/$Name" -ForegroundColor Yellow
        return
    }

    $common = @("--organization", $OrganizationUrl, "--project", $Project, "--group-id", $groupId, "--name", $Name)
    $errPath = Join-Path ([System.IO.Path]::GetTempPath()) ("az-delete-variable-error-{0}.txt" -f ([System.Guid]::NewGuid()))
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & az pipelines variable-group variable delete @common --yes --output none 2> $errPath | Out-Null
        $exitCode = $LASTEXITCODE
        if ($exitCode -eq 0) {
            Write-Host "Deleted stale Azure DevOps variable: $GroupName/$Name" -ForegroundColor Green
            return
        }
        Write-Host "Azure DevOps variable already absent: $GroupName/$Name" -ForegroundColor Yellow
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        if (Test-Path -LiteralPath $errPath) { Remove-Item -LiteralPath $errPath -Force }
    }
}

function Normalize-EnvValue {
    param([AllowNull()][string]$Value)
    if ($null -eq $Value) { return "" }
    return $Value.Trim()
}

function Get-EnvValue {
    param([hashtable]$Map, [string]$Name)
    if (-not $Map.ContainsKey($Name)) { return "" }
    return Normalize-EnvValue -Value $Map[$Name]
}

function Get-KeyVaultSecretUrl {
    param([string]$VaultName, [string]$SecretName)
    $vault = $VaultName.Trim()
    $secret = $SecretName.Trim()
    if ([string]::IsNullOrWhiteSpace($vault) -or [string]::IsNullOrWhiteSpace($secret)) { return "" }
    return "https://$vault.vault.azure.net/secrets/$secret"
}

function Set-DefaultEnvValue {
    param([hashtable]$Map, [string]$Name, [string]$Value)
    if ([string]::IsNullOrWhiteSpace((Get-EnvValue -Map $Map -Name $Name)) -and -not [string]::IsNullOrWhiteSpace($Value)) {
        $Map[$Name] = $Value
    }
}

function Set-SystemStatusAzureDevOpsDefaults {
    param([hashtable]$EnvMap)

    Set-DefaultEnvValue -Map $EnvMap -Name "SYSTEM_STATUS_AZURE_DEVOPS_ORG_URL" -Value $OrganizationUrl.TrimEnd("/")
    Set-DefaultEnvValue -Map $EnvMap -Name "SYSTEM_STATUS_AZURE_DEVOPS_PROJECT" -Value $Project
    Set-DefaultEnvValue -Map $EnvMap -Name "SYSTEM_STATUS_AZURE_DEVOPS_TIMEOUT_SECONDS" -Value "5"
    Set-DefaultEnvValue -Map $EnvMap -Name "SYSTEM_STATUS_AZURE_DEVOPS_API_VERSION" -Value "7.1"
    Set-DefaultEnvValue `
        -Map $EnvMap `
        -Name "SYSTEM_STATUS_AZURE_DEVOPS_PAT_KEY_VAULT_URL" `
        -Value (Get-KeyVaultSecretUrl -VaultName $KeyVaultName -SecretName $SystemStatusAzureDevOpsPatSecretName)
}

function Assert-UiAuthConfiguration {
    param([hashtable]$EnvMap, [string]$SourceName)

    $provider = (Get-EnvValue -Map $EnvMap -Name "UI_AUTH_PROVIDER").ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($provider)) { $provider = "oidc" }
    if ($provider -notin @("oidc")) {
        throw "$SourceName UI_AUTH_PROVIDER must be oidc for Azure DevOps deploy sync. Password auth is no longer supported."
    }

    $sessionMode = (Get-EnvValue -Map $EnvMap -Name "API_AUTH_SESSION_MODE").ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($sessionMode)) { $sessionMode = "bearer" }
    if ($sessionMode -eq "cookie") {
        Write-Warning "$SourceName API_AUTH_SESSION_MODE=cookie is legacy API cookie mode; Azure DevOps deploy sync will write bearer."
        $sessionMode = "bearer"
    }
    if ($sessionMode -ne "bearer") {
        throw "$SourceName API_AUTH_SESSION_MODE must be bearer for Azure DevOps deploy sync."
    }

    $legacy = @("UI_SHARED_PASSWORD_HASH") + $UiBreakGlassVariableNames
    $configuredLegacy = @($legacy | Where-Object { -not [string]::IsNullOrWhiteSpace((Get-EnvValue -Map $EnvMap -Name $_)) })
    if ($configuredLegacy.Count -gt 0) {
        throw "$SourceName cookie/password auth environment variables are no longer supported: $($configuredLegacy -join ', ')."
    }

    $EnvMap["UI_AUTH_PROVIDER"] = "oidc"
    $EnvMap["API_AUTH_SESSION_MODE"] = "bearer"
}

function Test-StandardUiAuthInactiveVariable {
    param([string]$Name)
    return $Name -in $UiBreakGlassVariableNames
}

function Register-KeyVaultSecret {
    param(
        [string]$EnvName,
        [string]$Value,
        [string]$Source,
        [string[]]$SecretGroups
    )

    $secretName = ConvertTo-KeyVaultSecretName -Name $EnvName
    $fingerprint = Get-ValueFingerprint -Value $Value
    if ($script:KeyVaultSecretValuesByName.ContainsKey($secretName)) {
        if ($script:KeyVaultSecretValuesByName[$secretName] -ne $fingerprint) {
            $previousSource = $script:KeyVaultSecretSourcesByName[$secretName]
            throw "Secret '$secretName' maps to multiple different local values. Sources: $previousSource and $Source. Split or rename before syncing."
        }
    }
    else {
        $script:KeyVaultSecretValuesByName[$secretName] = $fingerprint
        $script:KeyVaultSecretSourcesByName[$secretName] = $Source
        if ($DryRun) {
            Write-Host "[DRY RUN] Would set Key Vault secret: $secretName from $Source" -ForegroundColor Yellow
        }
        else {
            Invoke-AzJson -Arguments @(
                "keyvault", "secret", "set",
                "--vault-name", $KeyVaultName,
                "--name", $secretName,
                "--value", $Value,
                "--output", "none"
            ) | Out-Null
            Write-Host "Synced Key Vault secret: $secretName" -ForegroundColor Green
        }
    }

    foreach ($groupName in $SecretGroups) {
        if (-not $script:SecretGroupSelections.ContainsKey($groupName)) {
            $script:SecretGroupSelections[$groupName] = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
        }
        [void]$script:SecretGroupSelections[$groupName].Add($secretName)
    }
}

function Sync-EnvFilesToAzureDevOps {
    foreach ($groupName in $PlainVariableGroups) {
        Ensure-PlainVariableGroup -Name $groupName | Out-Null
    }

    foreach ($repoSpec in $RepoSpecs) {
        $envPath = Get-FirstExistingEnvPath -RepoSpec $repoSpec
        $envMap = Parse-EnvFile -Path $envPath
        $contractMap = Load-EnvContract -Repo $repoSpec.Repo
        if ($repoSpec.Repo -eq "asset-allocation-control-plane") {
            Set-SystemStatusAzureDevOpsDefaults -EnvMap $envMap
        }
        $undocumented = @($envMap.Keys | Where-Object { -not $contractMap.ContainsKey($_) } | Sort-Object -Unique)
        if ($undocumented.Count -gt 0) {
            $message = "{0} contains undocumented keys: {1}" -f $envPath, ($undocumented -join ", ")
            if ($IgnoreUndocumentedKeys) {
                Write-Warning $message
            }
            else {
                throw $message
            }
        }
        $hasUiAuthContract = $contractMap.ContainsKey("UI_AUTH_PROVIDER")
        if ($hasUiAuthContract) {
            Assert-UiAuthConfiguration -EnvMap $envMap -SourceName ("{0}/{1}" -f $repoSpec.Repo, (Split-Path -Leaf $envPath))
        }
        $standardUiAuth = $hasUiAuthContract -and ((Get-EnvValue -Map $envMap -Name "UI_AUTH_PROVIDER") -ne "password")

        Write-Host "Syncing $($repoSpec.Repo) from $envPath" -ForegroundColor Cyan
        foreach ($key in ($contractMap.Keys | Sort-Object)) {
            $entry = $contractMap[$key]
            $storage = Get-StorageClass -ContractRow $entry
            if ($standardUiAuth -and (Test-StandardUiAuthInactiveVariable -Name $key)) {
                Remove-AdoVariable -GroupName $repoSpec.VariableGroup -Name $key
                continue
            }
            if ($standardUiAuth -and $key -eq "UI_SHARED_PASSWORD_HASH") {
                Write-Host "Skipping inactive break-glass secret: $($repoSpec.Repo)/$key"
                continue
            }
            if ($storage -eq "feed") {
                Write-Host "Skipping feed-managed setting: $($repoSpec.Repo)/$key"
                continue
            }
            if ($storage -notin @("variable", "keyvault", "secret")) { continue }
            $value = if ($envMap.ContainsKey($key)) { $envMap[$key] } else { "" }
            if ([string]::IsNullOrWhiteSpace($value)) {
                Write-Host ("Skipping empty {0}: {1}/{2}" -f $storage, $repoSpec.Repo, $key) -ForegroundColor Yellow
                continue
            }
            if ($storage -eq "variable") {
                Set-AdoVariable -GroupName $repoSpec.VariableGroup -Name $key -Value $value
                continue
            }
            Register-KeyVaultSecret -EnvName $key -Value $value -Source ("{0}/{1}" -f $repoSpec.Repo, (Split-Path -Leaf $envPath)) -SecretGroups $repoSpec.SecretGroups
        }
    }

    foreach ($group in $KeyVaultVariableGroups) {
        $selected = @()
        if ($script:SecretGroupSelections.ContainsKey($group.Name)) {
            $selected = @($script:SecretGroupSelections[$group.Name] | Sort-Object)
        }
        Ensure-KeyVaultVariableGroup -Name $group.Name -ServiceConnectionName $group.ServiceConnectionName -SecretNames $selected
    }
}

function Get-ResourceIdForPipelinePermission {
    param(
        [string]$ResourceType,
        [string]$ResourceName
    )

    switch ($ResourceType) {
        "endpoint" {
            if (-not $script:ServiceConnectionByName.ContainsKey($ResourceName)) { throw "Service connection '$ResourceName' not found." }
            return $script:ServiceConnectionByName[$ResourceName].id
        }
        "variablegroup" {
            if (-not $script:VariableGroupByName.ContainsKey($ResourceName)) { throw "Variable group '$ResourceName' not found." }
            return [string]$script:VariableGroupByName[$ResourceName].id
        }
        "environment" {
            if (-not $script:EnvironmentByName.ContainsKey($ResourceName)) { throw "Environment '$ResourceName' not found." }
            return [string]$script:EnvironmentByName[$ResourceName].id
        }
        default {
            throw "Unsupported protected resource type '$ResourceType'."
        }
    }
}

function Ensure-PipelinePermission {
    param(
        [string]$ResourceType,
        [string]$ResourceName,
        [string[]]$PipelineNames
    )

    $resourceId = Get-ResourceIdForPipelinePermission -ResourceType $ResourceType -ResourceName $ResourceName
    $pipelinePermissions = New-Object System.Collections.Generic.List[object]
    foreach ($pipelineName in $PipelineNames) {
        if (-not $script:PipelineByName.ContainsKey($pipelineName)) { throw "Pipeline '$pipelineName' not found for $ResourceType '$ResourceName'." }
        $pipelinePermissions.Add(@{
            id = [int]$script:PipelineByName[$pipelineName].id
            authorized = $true
        })
    }
    $body = @{
        pipelines = $pipelinePermissions.ToArray()
    }
    Invoke-Ado -Area "pipelinePermissions" -Resource "pipelinePermissions" -RouteParameters @{
        project = $Project
        resourceType = $ResourceType
        resourceId = $resourceId
    } -Method "PATCH" -Body $body -ApiVersion "7.1-preview" | Out-Null
    Write-Host ("Authorized {0} pipeline(s) for {1}: {2}" -f $pipelinePermissions.Count, $ResourceType, $ResourceName) -ForegroundColor Green
}

function Ensure-PipelineAuthorizations {
    foreach ($authorization in $PipelineAuthorizations) {
        Ensure-PipelinePermission -ResourceType $authorization.ResourceType -ResourceName $authorization.ResourceName -PipelineNames $authorization.PipelineNames
    }
    foreach ($environmentName in $EnvironmentPipelineAuthorizations.Keys) {
        Ensure-PipelinePermission -ResourceType "environment" -ResourceName $environmentName -PipelineNames $EnvironmentPipelineAuthorizations[$environmentName]
    }
}

function Get-CurrentAdoUserId {
    $account = Invoke-AzJson -Arguments @("account", "show", "--output", "json")
    if ($null -eq $account -or $null -eq $account.user -or [string]::IsNullOrWhiteSpace($account.user.name)) {
        throw "Could not resolve az account user."
    }
    $userName = $account.user.name
    $user = Invoke-AzJson -Arguments @("devops", "user", "show", "--organization", $OrganizationUrl, "--user", $userName, "--output", "json")
    if ($null -eq $user -or [string]::IsNullOrWhiteSpace($user.id)) {
        throw "Could not resolve Azure DevOps user id for '$userName'."
    }
    return $user.id
}

function Get-EnvironmentChecks {
    param([string]$EnvironmentId)
    return Invoke-Ado -Area "pipelineschecks" -Resource "configurations" -RouteParameters @{ project = $Project } -QueryParameters @{
        resourceType = "environment"
        resourceId = $EnvironmentId
        '$expand' = "settings"
    } -ApiVersion "7.1-preview"
}

function Test-EnvironmentCheckExists {
    param(
        [object]$Checks,
        [string]$TypeId,
        [string]$DisplayName
    )
    foreach ($check in (ConvertTo-List $Checks)) {
        if ($check.type -and $check.type.id -and $check.type.id.ToString().ToLowerInvariant() -eq $TypeId.ToLowerInvariant()) {
            if ([string]::IsNullOrWhiteSpace($DisplayName)) { return $true }
            if ($check.settings -and $check.settings.displayName -eq $DisplayName) { return $true }
            if ($check.type.name -eq $DisplayName) { return $true }
        }
    }
    return $false
}

function Add-EnvironmentCheck {
    param([object]$Body)
    Invoke-Ado -Area "pipelineschecks" -Resource "configurations" -RouteParameters @{ project = $Project } -Method "POST" -Body $Body -ApiVersion "7.1-preview" | Out-Null
}

function Ensure-EnvironmentChecks {
    $approverId = Get-CurrentAdoUserId
    foreach ($environmentName in $EnvironmentNames) {
        if (-not $script:EnvironmentByName.ContainsKey($environmentName)) { throw "Environment '$environmentName' not found." }
        $environment = $script:EnvironmentByName[$environmentName]
        $checks = Get-EnvironmentChecks -EnvironmentId $environment.id
        $resource = @{
            type = "environment"
            id = [string]$environment.id
            name = $environmentName
        }

        if (-not (Test-EnvironmentCheckExists -Checks $checks -TypeId "8c6f20a7-a545-4486-9777-f762fafe0d4d" -DisplayName "Approval")) {
            Add-EnvironmentCheck -Body @{
                settings = @{
                    approvers = @(@{ id = $approverId; displayName = $null })
                    executionOrder = "anyOrder"
                    minRequiredApprovers = 1
                    requesterCannotBeApprover = $false
                    instructions = "Approve production Asset Allocation deployment for $environmentName."
                    blockedApprovers = @()
                }
                timeout = 43200
                type = @{
                    id = "8c6f20a7-a545-4486-9777-f762fafe0d4d"
                    name = "Approval"
                }
                resource = $resource
            }
            Write-Host "Added manual approval check: $environmentName" -ForegroundColor Green
        }
        else {
            Write-Host "Manual approval check exists: $environmentName" -ForegroundColor Green
        }

        if (-not (Test-EnvironmentCheckExists -Checks $checks -TypeId "2ef31ad6-baa0-403a-8b45-2cbc9b4e5563" -DisplayName "")) {
            Add-EnvironmentCheck -Body @{
                settings = @{}
                timeout = 43200
                type = @{
                    id = "2ef31ad6-baa0-403a-8b45-2cbc9b4e5563"
                    name = "Exclusive lock"
                }
                resource = $resource
            }
            Write-Host "Added exclusive lock check: $environmentName" -ForegroundColor Green
        }
        else {
            Write-Host "Exclusive lock check exists: $environmentName" -ForegroundColor Green
        }

        if (-not (Test-EnvironmentCheckExists -Checks $checks -TypeId "fe1de3ee-a436-41b4-bb20-f6eb4cb879a7" -DisplayName "Branch control - main only")) {
            Add-EnvironmentCheck -Body @{
                settings = @{
                    displayName = "Branch control - main only"
                    definitionRef = @{
                        id = "86b05a0c-73e6-4f7d-b3cf-e38f3b39a75b"
                        name = "evaluatebranchProtection"
                        version = "0.0.1"
                    }
                    inputs = @{
                        allowedBranches = "refs/heads/main"
                        ensureProtectionOfBranch = "true"
                        allowUnknownStatusBranch = "false"
                    }
                }
                timeout = 1440
                type = @{
                    id = "fe1de3ee-a436-41b4-bb20-f6eb4cb879a7"
                    name = "Task Check"
                }
                resource = $resource
            }
            Write-Host "Added branch control check: $environmentName" -ForegroundColor Green
        }
        else {
            Write-Host "Branch control check exists: $environmentName" -ForegroundColor Green
        }
    }
}

function Get-PolicyConfigurations {
    return Invoke-Ado -Area "policy" -Resource "configurations" -RouteParameters @{ project = $Project } -ApiVersion "7.1"
}

function Get-ObjectProperty {
    param(
        [AllowNull()][object]$InputObject,
        [string]$Name
    )
    if ($null -eq $InputObject) { return $null }
    if ($InputObject -is [hashtable]) {
        if ($InputObject.ContainsKey($Name)) { return $InputObject[$Name] }
        return $null
    }
    $property = $InputObject.PSObject.Properties[$Name]
    if ($null -eq $property) { return $null }
    return $property.Value
}

function Get-PolicyKey {
    param([object]$Policy)
    $type = Get-ObjectProperty -InputObject $Policy -Name "type"
    $typeIdValue = Get-ObjectProperty -InputObject $type -Name "id"
    $typeId = if ($typeIdValue) { $typeIdValue.ToString().ToLowerInvariant() } else { "" }
    $repoId = ""
    $refName = ""
    $settings = Get-ObjectProperty -InputObject $Policy -Name "settings"
    $scopes = Get-ObjectProperty -InputObject $settings -Name "scope"
    if ($scopes -and @($scopes).Count -gt 0) {
        $scope = @($scopes)[0]
        $scopeRepoId = Get-ObjectProperty -InputObject $scope -Name "repositoryId"
        $scopeRefName = Get-ObjectProperty -InputObject $scope -Name "refName"
        if ($scopeRepoId) { $repoId = $scopeRepoId }
        if ($scopeRefName) { $refName = $scopeRefName }
    }
    $buildDefinitionIdValue = Get-ObjectProperty -InputObject $settings -Name "buildDefinitionId"
    $buildDefinitionId = if ($buildDefinitionIdValue) { $buildDefinitionIdValue } else { "" }
    return "$typeId|$repoId|$refName|$buildDefinitionId"
}

function Ensure-PolicyConfiguration {
    param(
        [string]$PolicyName,
        [hashtable]$Body
    )
    $existingPolicies = Get-PolicyConfigurations
    $targetKey = Get-PolicyKey -Policy ([pscustomobject]$Body)
    foreach ($policy in (ConvertTo-List $existingPolicies)) {
        if ((Get-PolicyKey -Policy $policy) -eq $targetKey) {
            Write-Host "Branch policy exists: $PolicyName" -ForegroundColor Green
            return
        }
    }
    Invoke-Ado -Area "policy" -Resource "configurations" -RouteParameters @{ project = $Project } -Method "POST" -Body $Body -ApiVersion "7.1" | Out-Null
    Write-Host "Created branch policy: $PolicyName" -ForegroundColor Green
}

function New-PolicyScope {
    param([string]$RepoId)
    return @(
        @{
            repositoryId = $RepoId
            refName = "refs/heads/main"
            matchKind = "Exact"
        }
    )
}

function Ensure-BranchPolicies {
    foreach ($repoSpec in $RepoSpecs) {
        $repoName = $repoSpec.Repo
        if (-not $script:RepoByName.ContainsKey($repoName)) { throw "Repo '$repoName' not found in Azure DevOps." }
        $repoId = $script:RepoByName[$repoName].id
        $scope = @((New-PolicyScope -RepoId $repoId))
        $buildPolicySpecs = @(
            @{
                PipelineName = $repoSpec.BuildPolicyPipeline
                PolicyName = "$repoName main build validation"
                DisplayName = "$repoName PR validation"
            }
        )
        if ($repoSpec.ContainsKey("SecurityPolicyPipeline") -and -not [string]::IsNullOrWhiteSpace($repoSpec.SecurityPolicyPipeline)) {
            $buildPolicySpecs += @{
                PipelineName = $repoSpec.SecurityPolicyPipeline
                PolicyName = "$repoName main security validation"
                DisplayName = "$repoName PR security validation"
            }
        }

        Ensure-PolicyConfiguration -PolicyName "$repoName main minimum reviewers" -Body @{
            isEnabled = $true
            isBlocking = $true
            type = @{ id = $PolicyTypeIds.MinimumReviewers }
            settings = @{
                minimumApproverCount = 1
                creatorVoteCounts = $true
                allowDownvotes = $false
                resetOnSourcePush = $true
                resetRejectionsOnSourcePush = $false
                requireVoteOnLastIteration = $false
                requireVoteOnEachIteration = $false
                blockLastPusherVote = $false
                scope = $scope
            }
        }

        foreach ($buildPolicySpec in $buildPolicySpecs) {
            if (-not $script:PipelineByName.ContainsKey($buildPolicySpec.PipelineName)) { throw "Pipeline '$($buildPolicySpec.PipelineName)' not found." }
            $buildPipelineId = [int]$script:PipelineByName[$buildPolicySpec.PipelineName].id
            Ensure-PolicyConfiguration -PolicyName $buildPolicySpec.PolicyName -Body @{
                isEnabled = $true
                isBlocking = $true
                type = @{ id = $PolicyTypeIds.BuildValidation }
                settings = @{
                    buildDefinitionId = $buildPipelineId
                    displayName = $buildPolicySpec.DisplayName
                    manualQueueOnly = $false
                    queueOnSourceUpdateOnly = $true
                    validDuration = 720
                    filenamePatterns = @()
                    scope = $scope
                }
            }
        }

        Ensure-PolicyConfiguration -PolicyName "$repoName main comment resolution" -Body @{
            isEnabled = $true
            isBlocking = $true
            type = @{ id = $PolicyTypeIds.CommentResolution }
            settings = @{
                scope = $scope
            }
        }

        Ensure-PolicyConfiguration -PolicyName "$repoName main squash merge only" -Body @{
            isEnabled = $true
            isBlocking = $true
            type = @{ id = $PolicyTypeIds.MergeTypes }
            settings = @{
                allowSquash = $true
                allowRebase = $false
                allowNoFastForward = $false
                allowRebaseMerge = $false
                scope = $scope
            }
        }

        Protect-MainBranchPermissions -RepoName $repoName -RepoId $repoId
    }
}

function Protect-MainBranchPermissions {
    param(
        [string]$RepoName,
        [string]$RepoId
    )

    $projectInfo = Get-ProjectInfo
    $groups = Invoke-AzJson -Arguments @("devops", "security", "group", "list", "--organization", $OrganizationUrl, "--project", $Project, "--output", "json")
    $contributors = @($groups.graphGroups | Where-Object { $_.principalName -eq "[$Project]\Contributors" } | Select-Object -First 1)
    if ($contributors.Count -eq 0) {
        Write-Warning "Could not find Contributors group; skipping direct-push bypass denial for $RepoName."
        return
    }
    $namespaceId = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87"
    $token = "repoV2/$($projectInfo.id)/$RepoId/refs/heads/main"
    $denyBypassBits = 8 + 128 + 32768
    if ($DryRun) {
        Write-Host "DRY RUN deny force-push and policy-bypass bits on $RepoName/main for Contributors" -ForegroundColor Yellow
        return
    }
    Invoke-AzJson -Arguments @(
        "devops", "security", "permission", "update",
        "--organization", $OrganizationUrl,
        "--namespace-id", $namespaceId,
        "--subject", $contributors.descriptor,
        "--token", $token,
        "--deny-bit", "$denyBypassBits",
        "--merge", "true",
        "--output", "json"
    ) | Out-Null
    Write-Host "Denied force-push and policy-bypass on $RepoName/main for Contributors" -ForegroundColor Green
}

Assert-Command -Name "az"

if (-not $SkipBootstrap) {
    if (-not (Test-Path -LiteralPath $BootstrapScriptPath)) {
        throw "Bootstrap script not found at $BootstrapScriptPath"
    }
    $bootstrapArgs = @(
        "-ExecutionPolicy", "Bypass",
        "-File", $BootstrapScriptPath,
        "-OrganizationUrl", $OrganizationUrl,
        "-Project", $Project,
        "-FeedName", $FeedName,
        "-KeyVaultName", $KeyVaultName
    )
    if ($DryRun) { $bootstrapArgs += "-DryRun" }
    if ($ProvisionAzureResources) { $bootstrapArgs += "-ProvisionAzureResources" }
    if ($CreatePipelines) { $bootstrapArgs += "-CreatePipelines" }
    Write-Host "Ensuring base Azure DevOps resources through bootstrap-project.ps1..." -ForegroundColor Cyan
    & powershell @bootstrapArgs
    if ($LASTEXITCODE -ne 0) { throw "bootstrap-project.ps1 failed." }
}

Refresh-AdoInventory

if (-not $SkipEnvSync) {
    Sync-EnvFilesToAzureDevOps
    Refresh-AdoInventory
}

if (-not $SkipPipelineAuthorizations) {
    Ensure-PipelineAuthorizations
}

if (-not $SkipEnvironmentChecks) {
    Ensure-EnvironmentChecks
}

if (-not $SkipBranchPolicies) {
    Ensure-BranchPolicies
}

Write-Host ""
Write-Host "Azure DevOps migration cutover setup is finalized. Stop here before running pipeline validation." -ForegroundColor Cyan
