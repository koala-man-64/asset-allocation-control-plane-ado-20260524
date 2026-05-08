param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $repoRoot ".env.web"
$contractPath = Join-Path $repoRoot "docs\ops\env-contract.csv"

if (-not (Test-Path -LiteralPath $contractPath)) {
    throw "Env contract not found at $contractPath"
}

function Read-EnvFile {
    param([string]$Path)
    $values = [ordered]@{}
    if (-not (Test-Path -LiteralPath $Path)) {
        return $values
    }
    foreach ($line in Get-Content -LiteralPath $Path) {
        $trimmed = $line.Trim()
        if ([string]::IsNullOrWhiteSpace($trimmed) -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) {
            continue
        }
        $name, $value = $trimmed.Split("=", 2)
        $values[$name.Trim()] = $value.Trim()
    }
    return $values
}

$contractRows = @(Import-Csv -Path $contractPath | Where-Object {
    $_.template -eq "true" -and $_.gitea_storage -in @("var", "secret")
})
$envValues = Read-EnvFile -Path $envPath

$planned = foreach ($row in $contractRows) {
    $name = [string]$row.name
    $storage = [string]$row.gitea_storage
    $hasValue = $envValues.Contains($name) -and -not [string]::IsNullOrWhiteSpace([string]$envValues[$name])
    [pscustomobject]@{
        name = $name
        storage = $storage
        hasLocalValue = $hasValue
    }
}

if ($DryRun) {
    $planned | Sort-Object name | Format-Table -AutoSize
    return
}

throw "Local Gitea variable and secret API sync is not implemented. Run with -DryRun, then create the listed values in local Gitea."
