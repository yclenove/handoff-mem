<#
.SYNOPSIS
Zero-intrusion installer for handoff-mem across Antigravity, Claude Code, Codex CLI, Cursor, Cline, and OpenCode.
Never overwrites existing private user skills or injects CLAUDE.md into project subdirectories.
#>
[CmdletBinding()]
param(
    [ValidateSet("all", "antigravity", "claude-code", "codex", "cursor", "cline", "opencode")]
    [string]$Target = "all",
    [string]$Workspace = (Get-Location).Path,
    [switch]$DryRun,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillSrc = Join-Path $ScriptDir "skills\handoff-mem\SKILL.md"

$CursorRuleFallback = @"
---
description: Cache-aware session governance, lossless handoff, and state-machine cold memory rules
globs:
alwaysApply: true
---

# handoff-mem Session Governance

- Treat the active chat window as temporary working RAM, not long-term memory.
- Never switch windows on fixed turn counts; evaluate Accuracy (A) x Flow (F) x Media Wire Bytes (W5) x Prompt Cache TTL.
- Protect warm Prompt Cache windows (5-10 min): avoid breaking prefix discounts in YELLOW zone; prefer zero-loss opportunistic handoff once idle exceeds cache TTL.
- Never interrupt an active Freeze Zone (mid-refactor / unconfirmed external ops); finish a recoverable checkpoint first.
- Pack multi-image screenshots into a single contact sheet via ``handoff-mem slim`` before attaching.
- Use the 6 ``handoff-mem`` MCP tools (``session_status``, ``memory_search``, ``memory_detail``, ``memory_record``, ``receipt_search``, ``handoff_create``) instead of pasting raw logs.
- Never revive ``[DEAD_END / 禁区]`` approaches or ``superseded`` decisions.
"@

function Install-SkillFile {
    param([string]$Destination)
    if (-not (Test-Path $SkillSrc)) {
        Write-Warning "SKILL.md not found at $SkillSrc"
        return
    }
    if ((Test-Path $Destination) -and (-not $Force)) {
        Write-Host "[skip] Existing file preserved: $Destination (pass -Force to update handoff-mem skill)"
        return
    }
    if ($DryRun) {
        Write-Host "[dry-run] Would install skill -> $Destination"
    } else {
        $parent = Split-Path -Parent $Destination
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
        Copy-Item -Path $SkillSrc -Destination $Destination -Force
        Write-Host "[ok] Installed skill -> $Destination"
    }
}

if ($Target -eq "all" -or $Target -eq "antigravity") {
    $dst = Join-Path $HOME ".agents\skills\handoff-mem\SKILL.md"
    Install-SkillFile -Destination $dst
    Write-Host "[info] Antigravity MCP snippet: run 'handoff-mem install --target antigravity --dry-run'"
}

if ($Target -eq "all" -or $Target -eq "claude-code") {
    $dst = Join-Path $HOME ".claude\skills\handoff-mem\SKILL.md"
    Install-SkillFile -Destination $dst
    Write-Host "[info] Claude Code Hooks/MCP snippet: run 'handoff-mem install --target claude-code --dry-run'"
    Write-Host "[info] Note: handoff-mem never writes CLAUDE.md into your project subdirectories."
}

if ($Target -eq "all" -or $Target -eq "codex") {
    $dst = Join-Path $HOME ".agents\skills\handoff-mem\SKILL.md"
    Install-SkillFile -Destination $dst
    Write-Host "[info] Codex CLI 272K config snippet: run 'handoff-mem install --target codex --dry-run'"
}

if ($Target -eq "all" -or $Target -eq "cursor") {
    $dst = Join-Path $Workspace ".cursor\rules\handoff-mem.mdc"
    if ((Test-Path $dst) -and (-not $Force)) {
        Write-Host "[skip] Existing Cursor rule preserved: $dst"
    } elseif ($DryRun) {
        Write-Host "[dry-run] Would write Cursor rule -> $dst"
    } else {
        $parent = Split-Path -Parent $dst
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
        if (Get-Command handoff-mem -ErrorAction SilentlyContinue) {
            $cliArgs = @("install", "--target", "cursor", "--workspace", $Workspace)
            if ($Force) { $cliArgs += "--force" }
            & handoff-mem @cliArgs | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Write-Error "handoff-mem install failed with exit code $LASTEXITCODE"
                exit $LASTEXITCODE
            }
        } else {
            $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
            [System.IO.File]::WriteAllText($dst, $CursorRuleFallback + "`n", $utf8NoBom)
        }
        Write-Host "[ok] Installed Cursor rule -> $dst"
    }
}

if ($Target -eq "all" -or $Target -eq "cline") {
    Write-Host "[info] Cline rules snippet: run 'handoff-mem install --target cline --dry-run'"
}

if ($Target -eq "all" -or $Target -eq "opencode") {
    Write-Host "[info] OpenCode MCP snippet: run 'handoff-mem install --target opencode --dry-run'"
}

Write-Host "Done (target=$Target, dry_run=$DryRun)."
