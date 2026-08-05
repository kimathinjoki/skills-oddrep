<#
.SYNOPSIS
Remote installer for the Codex <-> Claude collaboration skills on Windows.

.DESCRIPTION
Installs the skill definitions for the current user. It never activates Git
hooks, changes Git configuration, installs packages, or authenticates a CLI.

Windows is deliberately skills-only. The review gate
(review-hooks/review_gate/store.py) and the Codex subagent ledger
(route-codex-subagents/scripts/subagent_ledger.py) both import fcntl for
advisory file locking, which exists only on POSIX. A native Windows Python
raises ImportError before either can run, and their locking is what makes the
rolling spend ledger and the fan-out budget safe under concurrency. Run those
under WSL instead; -IncludeReviewHooks copies the files for a WSL-side install
but still does not activate anything.

.EXAMPLE
irm https://raw.githubusercontent.com/kimathinjoki/skills-oddrep/main/install-remote.ps1 | iex

.EXAMPLE
# With arguments, or to review the script before running it:
irm https://raw.githubusercontent.com/kimathinjoki/skills-oddrep/main/install-remote.ps1 -OutFile install-remote.ps1
Get-Content .\install-remote.ps1 | more
.\install-remote.ps1 -DryRun
#>

[CmdletBinding()]
param(
    [string]$SourceRepo = 'kimathinjoki/skills-oddrep',
    [string]$Ref = 'main',
    [string]$FromDir = '',
    [string]$Repo = '',
    [switch]$Force,
    [switch]$SkipFrontendDelegation,
    [switch]$IncludeReviewHooks,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Write-Info { param([string]$Message) Write-Host "[skills-remote] $Message" }
function Write-Warn { param([string]$Message) Write-Warning "[skills-remote] $Message" }
function Stop-WithError {
    param([string]$Message)
    Write-Error "[skills-remote] $Message"
    exit 2
}

$workRoot = $null

function Get-Bundle {
    param([string]$Repository, [string]$Reference)

    $script:workRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("skills-remote-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $script:workRoot -Force | Out-Null

    $archive = Join-Path $script:workRoot 'bundle.zip'
    # codeload accepts a branch, tag, or commit sha in the same position.
    $url = "https://codeload.github.com/$Repository/zip/$Reference"
    Write-Info "fetching $Repository@$Reference"

    try {
        Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing
    }
    catch {
        Stop-WithError "download failed: $url ($($_.Exception.Message))"
    }

    $extract = Join-Path $script:workRoot 'extract'
    try {
        Expand-Archive -LiteralPath $archive -DestinationPath $extract -Force
    }
    catch {
        Stop-WithError "the downloaded archive could not be extracted: $($_.Exception.Message)"
    }

    # GitHub names the archive root <repo>-<ref with slashes replaced>. Resolve
    # it by inspection rather than reconstructing that transformation.
    $roots = @(Get-ChildItem -LiteralPath $extract -Directory)
    if ($roots.Count -ne 1) {
        Stop-WithError "expected exactly one bundle directory in the archive, found $($roots.Count)"
    }
    return $roots[0].FullName
}

function Copy-SkillTree {
    param(
        [string]$Source,
        [string]$DestinationRoot,
        [ref]$DriftFound,
        [System.Collections.ArrayList]$Planned
    )

    $name = Split-Path -Leaf $Source
    # Both names, or the alias would install pointing at a primary that was
    # skipped and read as a broken skill rather than an absent one.
    if ($SkipFrontendDelegation -and
        ($name -eq 'frontend' -or $name -eq 'delegate-frontend-to-claude')) {
        Write-Info "skipping $name by request"
        return
    }

    $destination = Join-Path $DestinationRoot $name
    $existing = Get-Item -LiteralPath $destination -ErrorAction SilentlyContinue

    if ($null -ne $existing -and $existing.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Warn "refusing to write through a reparse point: $destination"
        $DriftFound.Value = $true
        return
    }

    if ($null -ne $existing) {
        $sourceFiles = Get-ChildItem -LiteralPath $Source -Recurse -File |
            ForEach-Object { $_.FullName.Substring($Source.Length).Replace('\', '/') + ':' + (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash } |
            Sort-Object
        $destinationFiles = Get-ChildItem -LiteralPath $destination -Recurse -File |
            ForEach-Object { $_.FullName.Substring($destination.Length).Replace('\', '/') + ':' + (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash } |
            Sort-Object
        if (Compare-Object -ReferenceObject @($sourceFiles) -DifferenceObject @($destinationFiles)) {
            Write-Warn "drift detected in $destination"
            $DriftFound.Value = $true
        }
    }

    [void]$Planned.Add([pscustomobject]@{ Source = $Source; Destination = $destination })
}

Write-Info "platform: windows ($([System.Environment]::OSVersion.Version))"
Write-Warn 'Windows installs skills only. review_gate and subagent_ledger.py import'
Write-Warn 'fcntl, which native Windows Python does not provide. Use WSL for the'
Write-Warn 'review hooks and for cost-aware Codex subagent routing.'

if ($FromDir) {
    if (-not (Test-Path -LiteralPath $FromDir -PathType Container)) {
        Stop-WithError "-FromDir is not a directory: $FromDir"
    }
    $bundleRoot = (Resolve-Path -LiteralPath $FromDir).Path
    Write-Info "using local bundle: $bundleRoot"
}
else {
    $bundleRoot = Get-Bundle -Repository $SourceRepo -Reference $Ref
}

try {
    foreach ($required in @('.claude/skills', '.agents/skills', 'install.sh', 'review-hooks')) {
        $probe = Join-Path $bundleRoot ($required -replace '/', '\')
        if (-not (Test-Path -LiteralPath $probe)) {
            Stop-WithError "bundle is missing $required; wrong ref or incomplete download"
        }
    }

    if ($Repo) {
        # install.sh is a Bash 4 script and review-hooks needs POSIX locking, so
        # a repository install belongs to WSL or Git Bash, not PowerShell.
        Stop-WithError @'
-Repo is not supported on Windows PowerShell. The bundle installer is a Bash 4
script and the review runtime needs POSIX file locking. Run the POSIX installer
from WSL instead:

  wsl bash -c "curl -fsSL https://raw.githubusercontent.com/kimathinjoki/skills-oddrep/main/install-remote.sh | sh -s -- --repo /path/to/repo"
'@
    }

    $userRoot = if ($env:USERPROFILE) { $env:USERPROFILE } elseif ($HOME) { $HOME } else { $null }
    if (-not $userRoot) {
        Stop-WithError 'neither USERPROFILE nor HOME is set'
    }

    $claudeDestination = Join-Path $userRoot '.claude\skills'
    $agentsDestination = Join-Path $userRoot '.agents\skills'

    Write-Info 'user skill roots:'
    Write-Info "  $claudeDestination"
    Write-Info "  $agentsDestination"

    $driftFound = $false
    $planned = [System.Collections.ArrayList]::new()

    foreach ($skill in Get-ChildItem -LiteralPath (Join-Path $bundleRoot '.claude\skills') -Directory) {
        Copy-SkillTree -Source $skill.FullName -DestinationRoot $claudeDestination -DriftFound ([ref]$driftFound) -Planned $planned
    }
    foreach ($skill in Get-ChildItem -LiteralPath (Join-Path $bundleRoot '.agents\skills') -Directory) {
        Copy-SkillTree -Source $skill.FullName -DestinationRoot $agentsDestination -DriftFound ([ref]$driftFound) -Planned $planned
    }

    if ($planned.Count -eq 0) {
        Stop-WithError 'no skills were found in the bundle'
    }

    if ($driftFound -and -not $Force) {
        Write-Warn 'existing user skills differ from this bundle; nothing was written'
        Write-Warn 'inspect the differences, then rerun with -Force to update them'
        exit 2
    }

    if ($DryRun) {
        foreach ($item in $planned) {
            Write-Info "dry run: would install $($item.Destination)"
        }
        if ($IncludeReviewHooks) {
            Write-Info "dry run: would copy review-hooks to $(Join-Path $userRoot '.codex-claude-skills\review-hooks')"
        }
        Write-Info 'dry run: Git hooks and Git configuration would remain untouched'
        exit 0
    }

    New-Item -ItemType Directory -Path $claudeDestination -Force | Out-Null
    New-Item -ItemType Directory -Path $agentsDestination -Force | Out-Null

    foreach ($item in $planned) {
        $existing = Get-Item -LiteralPath $item.Destination -ErrorAction SilentlyContinue
        if ($null -ne $existing -and $existing.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            Write-Warn "reparse points are never overwritten: $($item.Destination)"
            continue
        }
        if ($null -ne $existing) {
            Remove-Item -LiteralPath $item.Destination -Recurse -Force
        }
        New-Item -ItemType Directory -Path $item.Destination -Force | Out-Null
        Copy-Item -Path (Join-Path $item.Source '*') -Destination $item.Destination -Recurse -Force
        Write-Info "installed $($item.Destination)"
    }

    if ($IncludeReviewHooks) {
        $hooksDestination = Join-Path $userRoot '.codex-claude-skills\review-hooks'
        if (Test-Path -LiteralPath $hooksDestination) {
            Remove-Item -LiteralPath $hooksDestination -Recurse -Force
        }
        New-Item -ItemType Directory -Path $hooksDestination -Force | Out-Null
        Copy-Item -Path (Join-Path $bundleRoot 'review-hooks\*') -Destination $hooksDestination -Recurse -Force
        Write-Info "copied review-hooks to $hooksDestination"
        Write-Warn 'these files are inert on Windows. Install them from WSL:'
        Write-Warn "  wsl bash -c 'REPO=/path/to/repo; \$REPO/review-hooks/install.sh --repo \$REPO --profile generic --dry-run'"
    }

    Write-Info 'user-level skills are installed'
    Write-Info 'Git hooks were not activated and Git configuration was not changed'

    if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
        Write-Warn 'the Claude Code CLI is not on PATH; Claude-owned skills cannot run yet'
    }
    if (-not (Get-Command codex -ErrorAction SilentlyContinue)) {
        Write-Warn 'the Codex CLI is not on PATH; Codex-owned skills cannot run yet'
    }
}
finally {
    if ($workRoot -and (Test-Path -LiteralPath $workRoot)) {
        Remove-Item -LiteralPath $workRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
