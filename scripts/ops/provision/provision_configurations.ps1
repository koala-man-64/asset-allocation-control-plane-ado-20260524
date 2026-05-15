param(
  [string]$Dsn = "",
  [string[]]$Family = @(),
  [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Resolve-RepoRoot {
  $current = (Resolve-Path $PSScriptRoot -ErrorAction Stop).Path
  while (-not [string]::IsNullOrWhiteSpace($current)) {
    if ((Test-Path (Join-Path $current "pyproject.toml")) -or (Test-Path (Join-Path $current ".codex"))) {
      return $current
    }
    $parent = Split-Path $current -Parent
    if ([string]::IsNullOrWhiteSpace($parent) -or $parent -eq $current) {
      break
    }
    $current = $parent
  }
  throw "Unable to locate repo root from $PSScriptRoot"
}

function Get-EnvValue {
  param(
    [Parameter(Mandatory = $true)][string]$Path,
    [Parameter(Mandatory = $true)][string]$Key
  )

  if (-not (Test-Path -LiteralPath $Path)) {
    return $null
  }

  foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
    if ($line -match "^\s*$([regex]::Escape($Key))\s*=\s*(.*)\s*$") {
      return $Matches[1].Trim().Trim('"').Trim("'")
    }
  }

  return $null
}

function Import-EnvFile {
  param(
    [Parameter(Mandatory = $true)][string]$Path
  )

  if (-not (Test-Path -LiteralPath $Path)) {
    return
  }

  foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
    if ($line -match "^\s*#" -or [string]::IsNullOrWhiteSpace($line)) {
      continue
    }
    if ($line -notmatch "^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$") {
      continue
    }

    $key = $Matches[1]
    $value = $Matches[2].Trim().Trim('"').Trim("'")
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($key))) {
      [Environment]::SetEnvironmentVariable($key, $value, "Process")
    }
  }
}

function Resolve-PostgresDsn {
  param([Parameter(Mandatory = $true)][string]$RepoRoot)

  if (-not [string]::IsNullOrWhiteSpace($Dsn)) {
    return $Dsn
  }

  $processDsn = [Environment]::GetEnvironmentVariable("POSTGRES_DSN")
  if (-not [string]::IsNullOrWhiteSpace($processDsn)) {
    return $processDsn
  }

  foreach ($envFileName in @(".env", ".env.web")) {
    $candidate = Join-Path $RepoRoot $envFileName
    $envDsn = Get-EnvValue -Path $candidate -Key "POSTGRES_DSN"
    if (-not [string]::IsNullOrWhiteSpace($envDsn)) {
      Write-Host "Loaded POSTGRES_DSN from $envFileName"
      return $envDsn
    }
  }

  throw "POSTGRES_DSN is not configured. Set POSTGRES_DSN, add it to .env or .env.web, or pass -Dsn."
}

$repoRoot = Resolve-RepoRoot
$resolvedDsn = Resolve-PostgresDsn -RepoRoot $repoRoot
$env:POSTGRES_DSN = $resolvedDsn
foreach ($envFileName in @(".env", ".env.web")) {
  Import-EnvFile -Path (Join-Path $repoRoot $envFileName)
}
$helper = Join-Path $repoRoot "scripts\ops\provision\provision_configurations.py"
if (-not (Test-Path -LiteralPath $helper)) {
  throw "Preset configuration helper not found: $helper"
}

$args = @($helper, "--dsn", $resolvedDsn)
foreach ($familyName in $Family) {
  if ([string]::IsNullOrWhiteSpace($familyName)) {
    throw "Configuration family values must be non-empty."
  }
  $args += @("--family", $familyName.Trim())
}

if ($Family.Count -eq 0) {
  Write-Host "Provisioning preset configurations: all registered families"
} else {
  Write-Host "Provisioning preset configurations: $($Family -join ', ')"
}
& $Python @args
if (-not $?) {
  throw "Preset configuration provisioning failed."
}
