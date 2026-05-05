param(
    [string]$Dsn = $env:POSTGRES_DSN,
    [Alias("MigrationsDir")]
    [string]$MigrationsPath = "deploy/sql/postgres/migrations",
    [switch]$UseDockerPsql,
    [string[]]$Only = @(),
    [string]$From = "",
    [string]$To = "",
    [switch]$DryRun,
    [switch]$BaselineExisting
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "../../..")).Path
$script:LedgerAvailable = $false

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

function Resolve-MigrationRoot {
    param(
        [Parameter(Mandatory = $true)][string]$Path
    )

    if ([System.IO.Path]::IsPathRooted($Path)) {
        $candidate = $Path
    }
    else {
        $candidate = Join-Path $RepoRoot $Path
    }

    if (-not (Test-Path -LiteralPath $candidate)) {
        throw "Migration path not found: $candidate"
    }

    return (Resolve-Path -LiteralPath $candidate -ErrorAction Stop).Path
}

function ConvertTo-SqlLiteral {
    param([AllowNull()][string]$Value)

    if ($null -eq $Value) {
        return "NULL"
    }

    return "'" + $Value.Replace("'", "''") + "'"
}

function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)

    $stream = [System.IO.File]::OpenRead($Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([System.BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha.Dispose()
        $stream.Dispose()
    }
}

function Assert-CommandExists {
    param([Parameter(Mandatory = $true)][string]$Name)

    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Missing required command '$Name'. Install it and retry."
    }
}

function Invoke-NativeCommandCapture {
    param(
        [Parameter(Mandatory = $true)][string]$Command,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$InputPath = ""
    )

    $stdoutPath = [System.IO.Path]::GetTempFileName()
    $stderrPath = [System.IO.Path]::GetTempFileName()
    $previousErrorActionPreference = $ErrorActionPreference

    try {
        if ((-not [string]::IsNullOrWhiteSpace($InputPath)) -and (-not (Test-Path -LiteralPath $InputPath))) {
            throw "Native command input file not found: $InputPath"
        }

        # Windows PowerShell turns native stderr into ErrorRecords. Capture it
        # explicitly and let the native exit code decide success or failure.
        $ErrorActionPreference = "Continue"
        if ([string]::IsNullOrWhiteSpace($InputPath)) {
            & $Command @Arguments 1> $stdoutPath 2> $stderrPath
        }
        else {
            Get-Content -LiteralPath $InputPath -Raw -Encoding UTF8 -ErrorAction Stop | & $Command @Arguments 1> $stdoutPath 2> $stderrPath
        }
        $exitCode = $LASTEXITCODE

        $stdout = @()
        if ((Get-Item -LiteralPath $stdoutPath).Length -gt 0) {
            $stdout = @(Get-Content -LiteralPath $stdoutPath -Encoding UTF8)
        }

        $stderr = @()
        if ((Get-Item -LiteralPath $stderrPath).Length -gt 0) {
            $stderr = @(Get-Content -LiteralPath $stderrPath -Encoding UTF8)
        }

        return [pscustomobject]@{
            ExitCode = $exitCode
            Stdout   = $stdout
            Stderr   = $stderr
        }
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        Remove-Item -LiteralPath $stdoutPath, $stderrPath -Force -ErrorAction SilentlyContinue
    }
}

function Format-NativeCommandOutput {
    param([Parameter(Mandatory = $true)]$Result)

    $lines = @()
    $lines += @($Result.Stderr | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $lines += @($Result.Stdout | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    return ($lines -join [Environment]::NewLine)
}

function Write-NativeCommandOutput {
    param([Parameter(Mandatory = $true)]$Result)

    foreach ($line in @($Result.Stdout)) {
        Write-Host $line
    }
    foreach ($line in @($Result.Stderr)) {
        Write-Host $line
    }
}

function Invoke-PsqlQuery {
    param(
        [Parameter(Mandatory = $true)][string]$Sql
    )

    if ($UseDockerPsql) {
        Assert-CommandExists -Name "docker"
        $dockerArgs = @("run", "--rm", "postgres:16-alpine", "psql", $Dsn)
        $dockerArgs += "-v"
        $dockerArgs += "ON_ERROR_STOP=1"
        $dockerArgs += "-At"
        $dockerArgs += "-c"
        $dockerArgs += $Sql
        $result = Invoke-NativeCommandCapture -Command "docker" -Arguments $dockerArgs
        if ($result.ExitCode -ne 0) {
            throw "psql failed for query with exit code $($result.ExitCode). $(Format-NativeCommandOutput -Result $result)"
        }
        return @($result.Stdout)
    }

    Assert-CommandExists -Name "psql"
    $psqlArgs = @($Dsn, "-v", "ON_ERROR_STOP=1", "-At", "-c", $Sql)
    $result = Invoke-NativeCommandCapture -Command "psql" -Arguments $psqlArgs
    if ($result.ExitCode -ne 0) {
        throw "psql failed for query with exit code $($result.ExitCode). $(Format-NativeCommandOutput -Result $result)"
    }
    return @($result.Stdout)
}

function Invoke-PsqlCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Sql
    )

    Invoke-PsqlQuery -Sql $Sql | Out-Null
}

function Invoke-PsqlFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path
    )

    if ($UseDockerPsql) {
        Assert-CommandExists -Name "docker"
        $dockerStdinPath = $Path
        $dockerArgs = @("run", "--rm", "-i", "postgres:16-alpine", "psql", $Dsn)
        $dockerArgs += "-v"
        $dockerArgs += "ON_ERROR_STOP=1"
        $dockerArgs += "-f"
        $dockerArgs += "-"
        $result = Invoke-NativeCommandCapture -Command "docker" -Arguments $dockerArgs -InputPath $dockerStdinPath
        if ($result.ExitCode -ne 0) {
            throw "psql failed for migration $Path with exit code $($result.ExitCode). $(Format-NativeCommandOutput -Result $result)"
        }
        Write-NativeCommandOutput -Result $result
        return
    }

    Assert-CommandExists -Name "psql"
    $psqlArgs = @($Dsn, "-v", "ON_ERROR_STOP=1", "-f", $Path)
    $result = Invoke-NativeCommandCapture -Command "psql" -Arguments $psqlArgs
    if ($result.ExitCode -ne 0) {
        throw "psql failed for migration $Path with exit code $($result.ExitCode). $(Format-NativeCommandOutput -Result $result)"
    }
    Write-NativeCommandOutput -Result $result
}

function Resolve-MigrationSelector {
    param(
        [Parameter(Mandatory = $true)][System.IO.FileInfo[]]$Migrations,
        [Parameter(Mandatory = $true)][string]$Selector
    )

    $trimmed = $Selector.Trim()
    if ([string]::IsNullOrWhiteSpace($trimmed)) {
        throw "Migration selector cannot be empty."
    }

    $matches = @($Migrations | Where-Object { $_.Name -ieq $trimmed -or $_.BaseName -ieq $trimmed })
    if ($matches.Count -eq 0) {
        $matches = @($Migrations | Where-Object { $_.Name.StartsWith($trimmed, [System.StringComparison]::OrdinalIgnoreCase) })
    }

    if ($matches.Count -eq 0) {
        throw "No migration matched selector '$Selector'."
    }
    if ($matches.Count -gt 1) {
        $names = ($matches | Select-Object -ExpandProperty Name) -join ", "
        throw "Migration selector '$Selector' is ambiguous. Matches: $names"
    }

    return $matches[0]
}

function Resolve-SelectedMigrations {
    param(
        [Parameter(Mandatory = $true)][System.IO.FileInfo[]]$Migrations
    )

    if ($Only.Count -gt 0 -and ((-not [string]::IsNullOrWhiteSpace($From)) -or (-not [string]::IsNullOrWhiteSpace($To)))) {
        throw "Use either -Only or -From/-To, not both."
    }

    $selected = @($Migrations)
    if ($Only.Count -gt 0) {
        $selectedNames = @{}
        foreach ($selector in $Only) {
            $match = Resolve-MigrationSelector -Migrations $Migrations -Selector $selector
            $selectedNames[$match.Name] = $true
        }
        $selected = @($Migrations | Where-Object { $selectedNames.ContainsKey($_.Name) })
    }
    else {
        $fromName = ""
        $toName = ""
        if (-not [string]::IsNullOrWhiteSpace($From)) {
            $fromName = (Resolve-MigrationSelector -Migrations $Migrations -Selector $From).Name
        }
        if (-not [string]::IsNullOrWhiteSpace($To)) {
            $toName = (Resolve-MigrationSelector -Migrations $Migrations -Selector $To).Name
        }
        if ($fromName -and $toName -and ([string]::CompareOrdinal($fromName, $toName) -gt 0)) {
            throw "-From migration '$fromName' sorts after -To migration '$toName'."
        }
        if ($fromName) {
            $selected = @($selected | Where-Object { [string]::CompareOrdinal($_.Name, $fromName) -ge 0 })
        }
        if ($toName) {
            $selected = @($selected | Where-Object { [string]::CompareOrdinal($_.Name, $toName) -le 0 })
        }
    }

    if ($selected.Count -eq 0) {
        throw "No migrations selected."
    }

    return $selected
}

function Test-MigrationLedgerExists {
    $rows = @(Invoke-PsqlQuery -Sql "SELECT CASE WHEN to_regclass('core.schema_migrations') IS NULL THEN '0' ELSE '1' END;")
    return ($rows.Count -gt 0 -and $rows[0].Trim() -eq "1")
}

function Ensure-MigrationLedger {
    $sql = @'
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.schema_migrations (
  filename TEXT PRIMARY KEY,
  checksum_sha256 TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('applied', 'failed', 'baselined')),
  applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  duration_ms INTEGER NOT NULL DEFAULT 0,
  error_message TEXT
);
'@
    Invoke-PsqlCommand -Sql $sql
    $script:LedgerAvailable = $true

    $legacyRows = @(Invoke-PsqlQuery -Sql "SELECT CASE WHEN to_regclass('public.schema_migrations') IS NULL THEN '0' ELSE '1' END;")
    if ($legacyRows.Count -gt 0 -and $legacyRows[0].Trim() -eq "1") {
        Write-Warning "Legacy public.schema_migrations exists and was left untouched. core.schema_migrations is authoritative for this runner."
    }
}

function Get-MigrationLedgerEntry {
    param([Parameter(Mandatory = $true)][string]$FileName)

    if (-not $script:LedgerAvailable) {
        return $null
    }

    $sql = @"
SELECT status || E'\t' || checksum_sha256
FROM core.schema_migrations
WHERE filename = $(ConvertTo-SqlLiteral $FileName);
"@
    $rows = @(Invoke-PsqlQuery -Sql $sql)
    if ($rows.Count -eq 0 -or [string]::IsNullOrWhiteSpace($rows[0])) {
        return $null
    }

    $parts = $rows[0] -split "`t", 2
    return [pscustomobject]@{
        Status   = $parts[0]
        Checksum = if ($parts.Count -gt 1) { $parts[1] } else { "" }
    }
}

function Set-MigrationLedgerEntry {
    param(
        [Parameter(Mandatory = $true)][string]$FileName,
        [Parameter(Mandatory = $true)][string]$Checksum,
        [Parameter(Mandatory = $true)][ValidateSet("applied", "failed", "baselined")][string]$Status,
        [Parameter(Mandatory = $true)][int]$DurationMs,
        [AllowNull()][string]$ErrorMessage
    )

    $errorSql = "NULL"
    if (-not [string]::IsNullOrWhiteSpace($ErrorMessage)) {
        $truncated = if ($ErrorMessage.Length -gt 2000) { $ErrorMessage.Substring(0, 2000) } else { $ErrorMessage }
        $errorSql = ConvertTo-SqlLiteral $truncated
    }

    $sql = @"
INSERT INTO core.schema_migrations (
  filename,
  checksum_sha256,
  status,
  applied_at,
  duration_ms,
  error_message
)
VALUES (
  $(ConvertTo-SqlLiteral $FileName),
  $(ConvertTo-SqlLiteral $Checksum),
  $(ConvertTo-SqlLiteral $Status),
  NOW(),
  $DurationMs,
  $errorSql
)
ON CONFLICT (filename)
DO UPDATE SET
  checksum_sha256 = EXCLUDED.checksum_sha256,
  status = EXCLUDED.status,
  applied_at = EXCLUDED.applied_at,
  duration_ms = EXCLUDED.duration_ms,
  error_message = EXCLUDED.error_message;
"@
    Invoke-PsqlCommand -Sql $sql
}

function Assert-BaselineSentinelObjects {
    $sql = @'
WITH required(object_name) AS (
  VALUES
    ('core.runtime_config'),
    ('core.trade_accounts'),
    ('core.broker_account_configurations'),
    ('core.broker_account_configuration_audit')
)
SELECT object_name
FROM required
WHERE to_regclass(object_name) IS NULL
ORDER BY object_name;
'@
    $missing = @(Invoke-PsqlQuery -Sql $sql | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    if ($missing.Count -gt 0) {
        throw "Cannot baseline existing database because required schema objects are missing: $($missing -join ', ')"
    }
}

if (-not $Dsn) {
    $Dsn = Get-EnvValue -Path (Join-Path $RepoRoot ".env") -Key "POSTGRES_DSN"
}

if (-not $Dsn) {
    $Dsn = Get-EnvValue -Path (Join-Path $RepoRoot ".env.web") -Key "POSTGRES_DSN"
}

if (-not $Dsn) {
    throw "POSTGRES_DSN is not configured. Set POSTGRES_DSN in `.env`, export it in the current shell, or pass -Dsn."
}

$MigrationRoot = Resolve-MigrationRoot -Path $MigrationsPath
$allMigrations = @(Get-ChildItem -LiteralPath $MigrationRoot -Filter "*.sql" | Sort-Object Name)
if ($allMigrations.Count -eq 0) {
    throw "No .sql migrations found in $MigrationRoot"
}

$selectedMigrations = @(Resolve-SelectedMigrations -Migrations $allMigrations)

if ($DryRun) {
    $script:LedgerAvailable = Test-MigrationLedgerExists
    if (-not $script:LedgerAvailable) {
        Write-Host "Migration ledger core.schema_migrations does not exist; all selected migrations are pending."
    }
}
else {
    Ensure-MigrationLedger
}

if ($BaselineExisting -and (-not $DryRun)) {
    Assert-BaselineSentinelObjects
}

foreach ($migration in $selectedMigrations) {
    $checksum = Get-FileSha256 -Path $migration.FullName
    $entry = Get-MigrationLedgerEntry -FileName $migration.Name

    if ($null -ne $entry -and $entry.Status -in @("applied", "baselined")) {
        if ($entry.Checksum -ne $checksum) {
            throw "Applied migration '$($migration.Name)' checksum changed. Ledger=$($entry.Checksum); file=$checksum."
        }
        Write-Host "Skipping already $($entry.Status) migration $($migration.Name)"
        continue
    }

    if ($DryRun) {
        $action = if ($BaselineExisting) { "Would baseline" } else { "Would apply" }
        Write-Host "$action migration $($migration.Name)"
        continue
    }

    if ($BaselineExisting) {
        Write-Host "Baselining existing migration $($migration.Name)"
        Set-MigrationLedgerEntry `
            -FileName $migration.Name `
            -Checksum $checksum `
            -Status "baselined" `
            -DurationMs 0 `
            -ErrorMessage $null
        continue
    }

    Write-Host "Applying migration $($migration.Name)"
    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        Invoke-PsqlFile -Path $migration.FullName
        $stopwatch.Stop()
        Set-MigrationLedgerEntry `
            -FileName $migration.Name `
            -Checksum $checksum `
            -Status "applied" `
            -DurationMs ([int]$stopwatch.ElapsedMilliseconds) `
            -ErrorMessage $null
    }
    catch {
        $stopwatch.Stop()
        Set-MigrationLedgerEntry `
            -FileName $migration.Name `
            -Checksum $checksum `
            -Status "failed" `
            -DurationMs ([int]$stopwatch.ElapsedMilliseconds) `
            -ErrorMessage $_.Exception.Message
        throw
    }
}
