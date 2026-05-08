param(
    [string]$Root = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"

$hostedGitDomain = "github" + ".com"
$hostedApiDomain = "api." + "github" + ".com"
$hostedNpmRegistry = "npm.pkg." + "github" + ".com"
$hostedActions = "Git" + "Hub Actions"
$hostedPackages = "Git" + "Hub Packages"
$hostedToken = "GITHUB" + "_TOKEN"
$hostedSyncScript = "sync-all-to-" + "github"
$hostedValidateScript = "validate_" + "github"
$hostedOutputFlag = "--" + "github-output"
$hostedOutputName = "github" + "_output"

$blockedTerms = @(
    $hostedGitDomain,
    $hostedApiDomain,
    "ghcr.io",
    $hostedNpmRegistry,
    $hostedPackages,
    $hostedActions,
    "actions/create-github-app-token",
    "token.actions.githubusercontent.com",
    "git fetch --all",
    $hostedToken,
    $hostedSyncScript,
    $hostedValidateScript,
    $hostedOutputFlag,
    $hostedOutputName
)
$blockedRegex = @(
    "FilePath `"gh`"",
    "Get-Command gh",
    "\bgh\s+(pr|repo|run|workflow|api|auth|secret|variable|get)\b"
)

$allowedGiteaWorkflowEnv = "\bGITHUB_(OUTPUT|SHA|STEP_SUMMARY|REF|REF_NAME|REPOSITORY|REPOSITORY_OWNER|EVENT_NAME|EVENT_PATH|RUN_ID|RUN_NUMBER|ACTOR|WORKSPACE)\b"
$textExtensions = @(
    ".bat", ".cmd", ".csv", ".dockerfile", ".env", ".ini", ".js", ".json", ".md",
    ".ps1", ".py", ".sh", ".toml", ".ts", ".tsx", ".txt", ".yaml", ".yml"
)
$excludedDirs = "\\(\.git|\.codex|\.claude|node_modules|dist|build|artifacts|\.venv|venv|__pycache__|\.pytest_cache|\.mypy_cache)\\"

$failures = New-Object System.Collections.Generic.List[object]

Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
    $extension = $_.Extension.ToLowerInvariant()
    $_.FullName -notmatch $excludedDirs -and
    $_.FullName -ne $PSCommandPath -and
    ($textExtensions -contains $extension -or $_.Name -like "Dockerfile*")
} | ForEach-Object {
    $relative = (Resolve-Path -LiteralPath $_.FullName -Relative).TrimStart(".\")
    $isWorkflow = $_.FullName -match "\\\.github\\workflows\\"
    $lineNumber = 0

    foreach ($line in Get-Content -LiteralPath $_.FullName -ErrorAction SilentlyContinue) {
        $lineNumber += 1

        if ($isWorkflow -and $line -match $allowedGiteaWorkflowEnv) {
            continue
        }
        if ($isWorkflow -and $line -match "\$\{\{\s*github\.") {
            continue
        }

        foreach ($term in $blockedTerms) {
            if ($line.Contains($term)) {
                $failures.Add([pscustomobject]@{ Path = $relative; Line = $lineNumber; Pattern = $term; Text = $line.Trim() })
            }
        }
        foreach ($pattern in $blockedRegex) {
            if ($line -match $pattern) {
                $failures.Add([pscustomobject]@{ Path = $relative; Line = $lineNumber; Pattern = $pattern; Text = $line.Trim() })
            }
        }
    }
}

if ($failures.Count -gt 0) {
    $failures | Sort-Object Path, Line, Pattern | Format-Table -AutoSize | Out-String | Write-Error
    exit 1
}

Write-Host "Local Gitea usage guardrail passed for $Root"
