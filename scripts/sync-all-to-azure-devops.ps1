param(
    [string]$OrganizationUrl = "https://dev.azure.com/rdprokes",
    [string]$Project = "AdaptiveAssetAllocation",
    [string]$VariableGroup = "vg-aa-prod-control-plane",
    [string]$EnvFilePath,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = Split-Path -Parent $PSScriptRoot
$envPath = if ($EnvFilePath) { $EnvFilePath } else { Join-Path $repoRoot ".env.web" }
$contractPath = Join-Path $repoRoot "docs\ops\env-contract.csv"

function Parse-EnvFile {
    param([string]$Path)
    $map = @{}
    foreach ($rawLine in (Get-Content $Path)) {
        $line = $rawLine.Trim()
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith("#") -or $line -notmatch "^([^=]+)=(.*)$") { continue }
        $map[$matches[1].Trim()] = $matches[2]
    }
    return $map
}

function Load-EnvContract {
    param([string]$Path)
    if (-not (Test-Path $Path)) { throw "Env contract not found at $Path" }
    $map = @{}
    foreach ($row in (Import-Csv -Path $Path)) {
        $name = (($row.name | Out-String).Trim())
        if ($name) { $map[$name] = $row }
    }
    return $map
}

$UiBreakGlassVariableNames = @(
    "UI_BREAK_GLASS_PASSWORD_ROLES",
    "UI_BREAK_GLASS_PASSWORD_ALLOWED_CIDRS",
    "UI_BREAK_GLASS_PASSWORD_EXPIRES_AT"
)

function Normalize-EnvValue {
    param([AllowNull()][string]$Value)
    if ($null -eq $Value) { return "" }
    return $Value.Trim()
}

function Test-TruthyValue {
    param([AllowNull()][string]$Value)
    $candidate = (Normalize-EnvValue -Value $Value).ToLowerInvariant()
    return $candidate -in @("1", "true", "yes", "y", "on")
}

function Get-EnvValue {
    param([hashtable]$Map, [string]$Name)
    if (-not $Map.ContainsKey($Name)) { return "" }
    return Normalize-EnvValue -Value $Map[$Name]
}

function Assert-UiAuthConfiguration {
    param([hashtable]$EnvMap, [string]$SourceName)

    $provider = (Get-EnvValue -Map $EnvMap -Name "UI_AUTH_PROVIDER").ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($provider)) { $provider = "oidc" }
    if ($provider -notin @("oidc", "password")) {
        throw "$SourceName UI_AUTH_PROVIDER must be oidc or password for Azure DevOps deploy sync."
    }

    $breakGlassEnabled = Test-TruthyValue -Value (Get-EnvValue -Map $EnvMap -Name "UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED")
    if ($breakGlassEnabled -and $provider -ne "password") {
        throw "$SourceName UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED=true requires UI_AUTH_PROVIDER=password."
    }

    if ($provider -ne "password") {
        $EnvMap["UI_AUTH_PROVIDER"] = "oidc"
        $EnvMap["UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED"] = "false"
        $EnvMap["UI_SHARED_PASSWORD_HASH"] = ""
        foreach ($key in $UiBreakGlassVariableNames) {
            $EnvMap[$key] = ""
        }
        return
    }

    if (-not $breakGlassEnabled) {
        throw "$SourceName UI_AUTH_PROVIDER=password requires UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED=true before syncing."
    }

    $sessionMode = (Get-EnvValue -Map $EnvMap -Name "API_AUTH_SESSION_MODE").ToLowerInvariant()
    if ($sessionMode -ne "cookie") {
        throw "$SourceName UI_AUTH_PROVIDER=password requires API_AUTH_SESSION_MODE=cookie before syncing."
    }

    $required = @("UI_SHARED_PASSWORD_HASH") + $UiBreakGlassVariableNames
    $missing = @($required | Where-Object { [string]::IsNullOrWhiteSpace((Get-EnvValue -Map $EnvMap -Name $_)) })
    if ($missing.Count -gt 0) {
        throw "$SourceName UI_AUTH_PROVIDER=password is missing required values: $($missing -join ', ')."
    }

    $EnvMap["UI_AUTH_PROVIDER"] = "password"
    $EnvMap["UI_BREAK_GLASS_PASSWORD_AUTH_ENABLED"] = "true"
}

function Test-StandardUiAuthInactiveVariable {
    param([string]$Name)
    return $Name -in $UiBreakGlassVariableNames
}

function Get-VariableGroupId {
    if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw "Azure CLI (az) is required to sync Azure DevOps variables." }
    $groupId = az pipelines variable-group list `
        --organization $OrganizationUrl `
        --project $Project `
        --group-name $VariableGroup `
        --query "[0].id" `
        --output tsv
    if ([string]::IsNullOrWhiteSpace($groupId)) { throw "Azure DevOps variable group '$VariableGroup' was not found in project '$Project'." }
    return $groupId.Trim()
}

function Set-AdoVariable {
    param([string]$GroupId, [string]$Name, [string]$Value)
    if ($DryRun) {
        Write-Host "[DRY RUN] Would set Azure DevOps variable $Name=$Value in $VariableGroup"
        return
    }
    $common = @("--organization", $OrganizationUrl, "--project", $Project, "--group-id", $GroupId, "--name", $Name)
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $updateOutput = az pipelines variable-group variable update @common --value $Value --output none 2>&1
        $updateExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($updateExitCode -eq 0) {
        Write-Host "Updated Azure DevOps variable: $Name" -ForegroundColor Green
        return
    }
    az pipelines variable-group variable create @common --value $Value --output none
    Write-Host "Created Azure DevOps variable: $Name" -ForegroundColor Green
}

function Remove-AdoVariable {
    param([string]$GroupId, [string]$Name)
    if ($DryRun) {
        Write-Host "[DRY RUN] Would delete stale Azure DevOps variable $Name in $VariableGroup"
        return
    }

    $common = @("--organization", $OrganizationUrl, "--project", $Project, "--group-id", $GroupId, "--name", $Name)
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $deleteOutput = az pipelines variable-group variable delete @common --yes --output none 2>&1
        $deleteExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($deleteExitCode -eq 0) {
        Write-Host "Deleted stale Azure DevOps variable: $Name" -ForegroundColor Green
        return
    }
    Write-Host "Azure DevOps variable already absent: $Name" -ForegroundColor Yellow
}

if (-not (Test-Path $envPath)) { throw ".env.web not found at $envPath. Run scripts/setup-env.ps1 first." }

$envMap = Parse-EnvFile -Path $envPath
$contractMap = Load-EnvContract -Path $contractPath
$undocumented = @($envMap.Keys | Where-Object { -not $contractMap.ContainsKey($_) } | Sort-Object -Unique)
if ($undocumented.Count -gt 0) { throw ".env.web contains undocumented keys: $($undocumented -join ', ')" }
Assert-UiAuthConfiguration -EnvMap $envMap -SourceName ".env.web"
$standardUiAuth = (Get-EnvValue -Map $envMap -Name "UI_AUTH_PROVIDER") -ne "password"

$groupId = Get-VariableGroupId
foreach ($key in ($contractMap.Keys | Sort-Object)) {
    $entry = $contractMap[$key]
    $storage = (($entry.ado_storage | Out-String).Trim()).ToLowerInvariant()
    if ($standardUiAuth -and (Test-StandardUiAuthInactiveVariable -Name $key)) {
        Remove-AdoVariable -GroupId $groupId -Name $key
        continue
    }
    if ($standardUiAuth -and $key -eq "UI_SHARED_PASSWORD_HASH") {
        Write-Host "Skipping inactive break-glass secret: $key"
        continue
    }
    if ($storage -eq "feed") {
        Write-Host "Skipping feed-managed setting: $key"
        continue
    }
    if ($storage -in @("keyvault", "secret")) {
        Write-Host "Skipping Key Vault-backed secret: $key"
        continue
    }
    if ($storage -ne "variable") { continue }
    $value = if ($envMap.ContainsKey($key)) { $envMap[$key] } else { "" }
    if ([string]::IsNullOrWhiteSpace($value)) {
        Write-Host "Skipping empty Azure DevOps variable: $key" -ForegroundColor Yellow
        continue
    }
    Set-AdoVariable -GroupId $groupId -Name $key -Value $value
}
