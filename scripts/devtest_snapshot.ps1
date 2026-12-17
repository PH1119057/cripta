<#
.SYNOPSIS
    Build an exact, tracked Git snapshot for the robot DEV/TEST rail.

.DESCRIPTION
    The archive contains only declared tracked project paths.  The robot
    trusted launcher verifies the package SHA, inventory and every file hash
    before staging it.  This script never reads SSH keys or local untracked
    files and never deploys to production.
##>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Commit,
    [string]$BaseCommit = "main",
    [string]$OutputDirectory = (Join-Path $PWD "devtest-snapshots")
)

$ErrorActionPreference = "Stop"
$resolvedCommit = (& git rev-parse --verify "$Commit^{commit}").Trim()
$tree = (& git rev-parse --verify "$resolvedCommit^{tree}").Trim()
$resolvedBase = (& git rev-parse --verify "$BaseCommit^{commit}").Trim()
$mergeBase = (& git merge-base $resolvedBase $resolvedCommit).Trim()
$changedFiles = @(& git diff --name-only $mergeBase $resolvedCommit)
if ($resolvedCommit -notmatch '^[0-9a-f]{40}$' -or $tree -notmatch '^[0-9a-f]{40}$') {
    throw "Git identity verification failed"
}
if ($resolvedBase -notmatch '^[0-9a-f]{40}$' -or $mergeBase -notmatch '^[0-9a-f]{40}$') {
    throw "Git base identity verification failed"
}

$requestedPaths = @(
    "AGENTS.md", ".python-version", "pyproject.toml", "uv.lock",
    "operations", "scripts/devtest_snapshot.ps1", "src", "tests", "config", "research/server"
)
$paths = @()
foreach ($candidatePath in $requestedPaths) {
    $present = @(& git ls-tree -r --name-only $resolvedCommit -- $candidatePath)
    if ($present.Count -gt 0) {
        $paths += $candidatePath
    }
}
$paths = @($paths)
$null = New-Item -ItemType Directory -Force -Path $OutputDirectory
$temp = Join-Path ([System.IO.Path]::GetTempPath()) ("cripta-devtest-" + [guid]::NewGuid().ToString("N"))
$null = New-Item -ItemType Directory -Path $temp
try {
    $archive = Join-Path $temp ($resolvedCommit + ".tar")
    & git -c core.autocrlf=false archive --format=tar --output=$archive --prefix=payload/ $resolvedCommit -- @paths
    if ($LASTEXITCODE -ne 0) { throw "git archive failed" }

    $files = @()
    $treeLines = & git ls-tree -r --format="%(objectname)`t%(path)" $resolvedCommit -- @paths
    foreach ($line in $treeLines) {
        $parts = $line -split "`t", 2
        if ($parts.Count -ne 2 -or $parts[1] -match '(^|/)\.\.?(/|$)') {
            throw "Unsafe Git path in inventory"
        }
        $files += [ordered]@{ path = $parts[1]; blob = $parts[0] }
    }
    if ($files.Count -eq 0) { throw "Empty snapshot inventory" }
    $packageSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLowerInvariant()
    $manifest = [ordered]@{
        schema = 1
        source_commit = $resolvedCommit
        source_tree = $tree
        base_commit = $resolvedBase
        changed_files = $changedFiles
        package_sha256 = $packageSha
        files = $files
        created_at_utc = [DateTime]::UtcNow.ToString("o")
        declared_paths = $paths
    }
    $manifestPath = Join-Path $OutputDirectory ($resolvedCommit + ".json")
    $archivePath = Join-Path $OutputDirectory ($resolvedCommit + ".tar")
    Copy-Item -LiteralPath $archive -Destination $archivePath -Force
    $manifestJson = $manifest | ConvertTo-Json -Depth 6
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($manifestPath, $manifestJson + [Environment]::NewLine, $utf8NoBom)
    Write-Output ("ARCHIVE=" + (Resolve-Path -LiteralPath $archivePath))
    Write-Output ("MANIFEST=" + (Resolve-Path -LiteralPath $manifestPath))
    Write-Output ("COMMIT=" + $resolvedCommit)
    Write-Output ("TREE=" + $tree)
    Write-Output ("PACKAGE_SHA256=" + $packageSha)
    Write-Output ("FILES=" + $files.Count)
}
finally {
    if (Test-Path -LiteralPath $temp) {
        Remove-Item -LiteralPath $temp -Recurse -Force
    }
}
