<#
.SYNOPSIS
Zero-friction one-line installer for handoff-mem (v0.3.0) — Windows PowerShell 5.1+ compatible.

Human interactive (remote one-liner):
  irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex

AI / CI non-blocking one-liner:
  $env:HANDOFF_MEM_YES='1'; irm https://raw.githubusercontent.com/yclenove/handoff-mem/main/install.ps1 | iex

Local repo usage:
  .\install.ps1 [-Yes] [-Target auto|all|...] [-DryRun] [-Uninstall] [-NoHooks]
#>
[CmdletBinding()]
param(
    [ValidateSet("", "auto", "all", "antigravity", "claude-code", "codex", "cursor", "cline", "opencode")]
    [string]$Target = "",
    [string]$Workspace = (Get-Location).Path,
    [string]$Role = "auto",
    [string]$VenvDir = "",
    [string]$RepoUrl = "https://github.com/yclenove/handoff-mem.git",
    [switch]$Yes,
    [switch]$DryRun,
    [switch]$PrintOnly,
    [switch]$Uninstall,
    [switch]$NoHooks,
    [switch]$NoInit,
    [switch]$NoProjectMcp,
    [switch]$PinWorkspace,
    [switch]$Force,
    [switch]$SkipPip
)

# Run entire installer inside an isolated child scope `& { ... }` (zero variable leakage into `irm | iex` caller scope,
# real-time unbuffered console streaming for interactive prompts, and guaranteed restoration of $ErrorActionPreference).
& {
    param(
        [string]$ScriptPath,
        [string]$Target,
        [string]$Workspace,
        [string]$Role,
        [string]$VenvDir,
        [string]$RepoUrl,
        [bool]$Yes,
        [bool]$DryRun,
        [bool]$PrintOnly,
        [bool]$Uninstall,
        [bool]$NoHooks,
        [bool]$NoInit,
        [bool]$NoProjectMcp,
        [bool]$PinWorkspace,
        [bool]$Force,
        [bool]$SkipPip
    )

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Stop"
    $IsIexMode = [string]::IsNullOrWhiteSpace($ScriptPath)
    $state = @{ ExitCode = 0 }

    function Test-EnvTruthy {
        param([string]$Val)
        if ([string]::IsNullOrWhiteSpace($Val)) { return $false }
        $norm = $Val.Trim().ToLowerInvariant()
        return ($norm -eq "1" -or $norm -eq "true" -or $norm -eq "yes")
    }

    function Invoke-NativeCommand {
        <#
        Execute a native binary safely under Windows PowerShell 5.1+ AND PowerShell 7+
        without turning native stderr warnings into terminating NativeCommandError exceptions.
        Sets $state.ExitCode strictly from $LASTEXITCODE and preserves caller's EAP.
        #>
        param(
            [string]$Exe,
            [string[]]$ArgsList,
            [switch]$Quiet
        )
        $oldEap = $ErrorActionPreference
        $hasNativePref = $null -ne (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue)
        $oldNativePref = $null
        if ($hasNativePref) {
            $oldNativePref = $PSNativeCommandUseErrorActionPreference
            $PSNativeCommandUseErrorActionPreference = $false
        }
        $ErrorActionPreference = "Continue"
        try {
            $global:LASTEXITCODE = 0
            if ($Quiet) {
                & $Exe @ArgsList *> $null
            } else {
                & $Exe @ArgsList
            }
            $state.ExitCode = [int]$LASTEXITCODE
        } finally {
            $ErrorActionPreference = $oldEap
            if ($hasNativePref) {
                $PSNativeCommandUseErrorActionPreference = $oldNativePref
            }
        }
    }

    function Complete-Installer {
        param(
            [int]$Code = 0,
            [string]$ErrorMessage = ""
        )
        if ($Code -ne 0) {
            if ($IsIexMode) {
                if ([string]::IsNullOrWhiteSpace($ErrorMessage)) {
                    $ErrorMessage = "handoff-mem installer exited with code $Code."
                }
                throw $ErrorMessage
            } else {
                if (-not [string]::IsNullOrWhiteSpace($ErrorMessage)) {
                    Write-Error $ErrorMessage
                }
                exit $Code
            }
        }
        if (-not $IsIexMode) {
            exit 0
        }
    }

    function Find-Python39 {
        $candidates = @()
        $pyCmd = Get-Command py -ErrorAction SilentlyContinue
        if ($pyCmd) {
            $candidates += ,@($pyCmd.Source, @("-3"))
        }
        foreach ($cmdName in @("python", "python3")) {
            $foundAll = Get-Command $cmdName -All -ErrorAction SilentlyContinue
            foreach ($item in $foundAll) {
                $src = $item.Source
                if ([string]::IsNullOrWhiteSpace($src)) { continue }
                # Skip Windows Store app-execution alias stubs that hang or open Microsoft Store
                if ($src -like "*\WindowsApps\*") { continue }
                $candidates += ,@($src, @())
            }
        }
        foreach ($entry in $candidates) {
            $exe = $entry[0]
            $prefix = $entry[1]
            $checkArgs = @()
            $checkArgs += $prefix
            $checkArgs += @("-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)")
            Invoke-NativeCommand -Exe $exe -ArgsList $checkArgs -Quiet
            if ($state.ExitCode -eq 0) {
                return ,@($exe, $prefix)
            }
        }
        return $null
    }

    try {
        # Apply environment overrides (especially useful under `irm ... | iex`)
        if (-not $Yes -and (Test-EnvTruthy $env:HANDOFF_MEM_YES)) { $Yes = $true }
        if (-not $DryRun -and (Test-EnvTruthy $env:HANDOFF_MEM_DRY_RUN)) { $DryRun = $true }
        if (-not $NoHooks -and (Test-EnvTruthy $env:HANDOFF_MEM_NO_HOOKS)) { $NoHooks = $true }
        if (-not $NoInit -and (Test-EnvTruthy $env:HANDOFF_MEM_NO_INIT)) { $NoInit = $true }
        if ([string]::IsNullOrWhiteSpace($Target) -and -not [string]::IsNullOrWhiteSpace($env:HANDOFF_MEM_TARGET)) {
            $Target = $env:HANDOFF_MEM_TARGET
        }
        if (-not [string]::IsNullOrWhiteSpace($env:HANDOFF_MEM_REPO_URL)) {
            $RepoUrl = $env:HANDOFF_MEM_REPO_URL
        }

        $ScriptDir = $null
        if (-not $IsIexMode) {
            $ScriptDir = Split-Path -Parent $ScriptPath
        }
        $IsLocalRepo = $false
        if ($ScriptDir -and (Test-Path (Join-Path $ScriptDir "pyproject.toml")) -and (Test-Path (Join-Path $ScriptDir "src\handoff_mem"))) {
            $IsLocalRepo = $true
        }

        # Determine isolated venv location
        if ([string]::IsNullOrWhiteSpace($VenvDir)) {
            if (-not [string]::IsNullOrWhiteSpace($env:HANDOFF_MEM_VENV)) {
                $VenvDir = $env:HANDOFF_MEM_VENV
            } elseif (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
                $VenvDir = Join-Path $env:LOCALAPPDATA "handoff-mem\venv"
            } else {
                $VenvDir = Join-Path $HOME ".handoff-mem\venv"
            }
        }

        $VenvCli = Join-Path $VenvDir "Scripts\handoff-mem.exe"
        $HmCli = $null
        $UseDirectPy = $false
        $PyEntry = $null
        $NoMutateVenv = $SkipPip -or $DryRun -or $PrintOnly -or $Uninstall

        if ($NoMutateVenv) {
            if (Test-Path $VenvCli) {
                $HmCli = $VenvCli
            } elseif (Get-Command handoff-mem -ErrorAction SilentlyContinue) {
                $HmCli = (Get-Command handoff-mem).Source
            } elseif ($IsLocalRepo) {
                $PyEntry = Find-Python39
                if ($PyEntry) {
                    $UseDirectPy = $true
                }
            }
        }

        # Never create a venv or run pip during DryRun / PrintOnly / Uninstall / SkipPip!
        if ($NoMutateVenv -and (-not $HmCli) -and (-not $UseDirectPy)) {
            if ($DryRun) {
                Write-Host "[dry-run] handoff-mem is not yet installed. Would create isolated venv at $VenvDir and install from $RepoUrl."
                Complete-Installer -Code 0
                return
            } elseif ($Uninstall) {
                Write-Host "[handoff-mem] No installed CLI found at $VenvCli or PATH. Nothing to uninstall."
                Complete-Installer -Code 0
                return
            } else {
                Complete-Installer -Code 1 -ErrorMessage "handoff-mem CLI not found. Re-run without -SkipPip / -PrintOnly to install."
                return
            }
        }

        if (-not $HmCli -and -not $UseDirectPy) {
            $PyEntry = Find-Python39
            if (-not $PyEntry) {
                Complete-Installer -Code 1 -ErrorMessage "Python 3.9+ is required to install handoff-mem. Install Python 3.9+ from https://www.python.org/downloads/ and re-run."
                return
            }

            $VenvPy = Join-Path $VenvDir "Scripts\python.exe"
            $VenvPip = Join-Path $VenvDir "Scripts\pip.exe"

            if (-not (Test-Path $VenvPy)) {
                Write-Host "[handoff-mem] Creating isolated virtual environment at $VenvDir..."
                $venvParent = Split-Path -Parent $VenvDir
                if (-not [string]::IsNullOrWhiteSpace($venvParent)) {
                    New-Item -ItemType Directory -Force -Path $venvParent | Out-Null
                }
                $venvArgs = @()
                $venvArgs += $PyEntry[1]
                $venvArgs += @("-m", "venv", $VenvDir)
                Invoke-NativeCommand -Exe $PyEntry[0] -ArgsList $venvArgs
                if ($state.ExitCode -ne 0) {
                    Complete-Installer -Code $state.ExitCode -ErrorMessage "Failed to create Python virtual environment at $VenvDir (exit $($state.ExitCode))."
                    return
                }
            }

            Invoke-NativeCommand -Exe $VenvPip -ArgsList @("install", "--quiet", "--upgrade", "pip") -Quiet

            if ($IsLocalRepo) {
                Write-Host "[handoff-mem] Installing from local repo ($ScriptDir) into $VenvDir..."
                Invoke-NativeCommand -Exe $VenvPip -ArgsList @("install", "--upgrade", "-e", ($ScriptDir + "[media]"))
                if ($state.ExitCode -ne 0) {
                    Write-Host "[handoff-mem] Optional Pillow [media] extra failed; falling back to pure-stdlib core..."
                    Invoke-NativeCommand -Exe $VenvPip -ArgsList @("install", "--upgrade", "-e", $ScriptDir)
                    if ($state.ExitCode -ne 0) {
                        Complete-Installer -Code $state.ExitCode -ErrorMessage "Failed to install handoff-mem core package (exit $($state.ExitCode))."
                        return
                    }
                }
            } else {
                Write-Host "[handoff-mem] Installing handoff-mem from $RepoUrl into $VenvDir..."
                Invoke-NativeCommand -Exe $VenvPip -ArgsList @("install", "--upgrade", ("handoff-mem[media] @ git+" + $RepoUrl))
                if ($state.ExitCode -ne 0) {
                    Write-Host "[handoff-mem] Optional Pillow [media] extra failed; falling back to pure-stdlib core..."
                    Invoke-NativeCommand -Exe $VenvPip -ArgsList @("install", "--upgrade", ("handoff-mem @ git+" + $RepoUrl))
                    if ($state.ExitCode -ne 0) {
                        Complete-Installer -Code $state.ExitCode -ErrorMessage "Failed to install handoff-mem core package (exit $($state.ExitCode))."
                        return
                    }
                }
            }

            $HmCli = $VenvCli
        }

        function Invoke-HandoffMem {
            param([string[]]$CliArgs)
            if ($UseDirectPy) {
                $srcPath = Join-Path $ScriptDir "src"
                $prevPyPath = $env:PYTHONPATH
                if ($prevPyPath) {
                    $env:PYTHONPATH = "$srcPath;$prevPyPath"
                } else {
                    $env:PYTHONPATH = $srcPath
                }
                try {
                    $fullArgs = @()
                    $fullArgs += $PyEntry[1]
                    $fullArgs += @("-m", "handoff_mem.cli")
                    $fullArgs += $CliArgs
                    Invoke-NativeCommand -Exe $PyEntry[0] -ArgsList $fullArgs
                } finally {
                    $env:PYTHONPATH = $prevPyPath
                }
            } else {
                Invoke-NativeCommand -Exe $HmCli -ArgsList $CliArgs
            }
        }

        # Route preview/snippet/uninstall to `install`; route all setup flows (including `-Target <h>`) to `setup`
        if ($DryRun -or $PrintOnly -or $Uninstall) {
            $effTarget = if ([string]::IsNullOrWhiteSpace($Target)) { "auto" } else { $Target }
            $instArgs = @("install", "--target", $effTarget, "--workspace", $Workspace, "--role", $Role)
            if ($Yes) { $instArgs += "--yes" }
            if ($DryRun) { $instArgs += "--dry-run" }
            if ($PrintOnly) { $instArgs += "--print-only" }
            if ($Uninstall) { $instArgs += "--uninstall" }
            if ($NoHooks) { $instArgs += "--no-hooks" }
            if ($NoProjectMcp) { $instArgs += "--no-project-mcp" }
            if ($PinWorkspace) { $instArgs += "--pin-workspace" }
            if ($Force) { $instArgs += "--force" }
            Invoke-HandoffMem -CliArgs $instArgs
            Complete-Installer -Code $state.ExitCode
            return
        }

        $setupArgs = @("setup", "--workspace", $Workspace, "--role", $Role)
        if (-not [string]::IsNullOrWhiteSpace($Target)) { $setupArgs += @("--target", $Target) }
        if ($NoHooks) { $setupArgs += "--no-hooks" }
        if ($NoInit) { $setupArgs += "--no-init" }
        if ($NoProjectMcp) { $setupArgs += "--no-project-mcp" }
        if ($PinWorkspace) { $setupArgs += "--pin-workspace" }
        if ($Force) { $setupArgs += "--force" }

        $isInputRedirected = $true
        try {
            $isInputRedirected = [Console]::IsInputRedirected
        } catch {
            $isInputRedirected = $true
        }
        $isNonInteractive = $Yes -or (-not [Environment]::UserInteractive) -or $isInputRedirected
        if ($isNonInteractive) {
            $setupArgs += "--yes"
        }

        Invoke-HandoffMem -CliArgs $setupArgs
        Complete-Installer -Code $state.ExitCode
    } finally {
        $ErrorActionPreference = $prevEap
    }
} $(if ($MyInvocation -and $MyInvocation.MyCommand) { $MyInvocation.MyCommand.Path } else { "" }) $Target $Workspace $Role $VenvDir $RepoUrl ([bool]$Yes) ([bool]$DryRun) ([bool]$PrintOnly) ([bool]$Uninstall) ([bool]$NoHooks) ([bool]$NoInit) ([bool]$NoProjectMcp) ([bool]$PinWorkspace) ([bool]$Force) ([bool]$SkipPip)
