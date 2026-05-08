param(
    [string]$OrganizationUrl = "https://dev.azure.com/rdprokes",
    [string]$Project = "AdaptiveAssetAllocation",
    [string]$FeedName = "asset-allocation-packages",
    [string]$KeyVaultName = "kv-aa-prod",
    [string]$KeyVaultServiceConnectionId = "",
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
    param([string]$Name, [switch]$KeyVaultBacked)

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
        if ([string]::IsNullOrWhiteSpace($KeyVaultServiceConnectionId)) {
            Write-Warning "Skipping Key Vault-backed variable group '$Name' because -KeyVaultServiceConnectionId was not supplied."
            return
        }
        $body = @{
            type = "AzureKeyVault"
            name = $Name
            description = "Key Vault-backed group for Asset Allocation prod secrets."
            variables = @{}
            providerData = @{
                serviceEndpointId = $KeyVaultServiceConnectionId
                vault = $KeyVaultName
            }
        }
        Invoke-Ado -Area "distributedtask" -Resource "variablegroups" -RouteParameters @{ project = $Project } -Method "POST" -Body $body -ApiVersion "7.1-preview.2" | Out-Null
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

    $json = & az devops service-endpoint list `
        --organization $OrganizationUrl `
        --project $Project `
        --query "[?name=='$Name']" `
        --output json
    $items = @($json | ConvertFrom-Json | Where-Object { $_ -and $_.name -eq $Name })
    if ($items.Count -eq 0) {
        Write-Warning "Missing service connection '$Name'. Create it as workload identity federation and authorize only the pipelines that need it."
        return
    }
    Write-Host "Service connection exists: $Name" -ForegroundColor Green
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

foreach ($name in @(
        "vg-aa-prod-secrets-runtime",
        "vg-aa-prod-secrets-packaging",
        "vg-aa-prod-secrets-crossrepo"
    )) {
    Ensure-VariableGroup -Name $name -KeyVaultBacked
}

foreach ($name in @(
        "sc-asset-allocation-prod-acr-push",
        "sc-asset-allocation-prod-deploy",
        "sc-asset-allocation-prod-infra",
        "sc-asset-allocation-package-publish"
    )) {
    Test-ServiceConnection -Name $name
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
Write-Host "Next: configure environment approvals/checks, branch policies, feed permissions, and service-connection pipeline authorization in Azure DevOps before production cutover." -ForegroundColor Cyan
