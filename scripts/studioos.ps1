<#
.SYNOPSIS  StudioOS operations from PowerShell (the same actions as the .bat scripts).
.EXAMPLE   powershell -File scripts\studioos.ps1 start
           powershell -File scripts\studioos.ps1 backup
.NOTES     Commands: setup | start [port] | stop | status | health | test [pytest args] | backup | backup-list | backup-verify <id> |
           restore <id> | check.   Set $env:STUDIOOS_PYTHON to use a specific interpreter (no venv or installs are touched by setup then).
           Windows PowerShell's execution policy is Restricted by default: run it as shown by your administrator's policy, or use the
           .bat scripts, which behave identically. Nothing here installs software, changes system settings or runs downloaded code.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Command = "help",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Py = if ($env:STUDIOOS_PYTHON) { $env:STUDIOOS_PYTHON } else { Join-Path $Root ".venv\Scripts\python.exe" }
$env:PYTHONPATH = Join-Path $Root "src"

function Invoke-Studio([string[]]$StudioArgs) {
    if (-not (Test-Path -LiteralPath $Py)) { Write-Error "Python interpreter not found: $Py. Run: scripts\studioos.ps1 setup"; exit 1 }
    & $Py -m studioos.studio.main @StudioArgs
    exit $LASTEXITCODE
}

switch ($Command.ToLowerInvariant()) {
    "setup" {
        if (-not $env:STUDIOOS_PYTHON) {
            if (-not (Test-Path -LiteralPath $Py)) { Write-Host "[setup] Creating .venv"; & python -m venv .venv; if ($LASTEXITCODE) { exit 1 } }
            & $Py -c "import pydantic, yaml, streamlit, pytest" 2>$null
            if ($LASTEXITCODE) { Write-Host "[setup] Installing requirements.txt"; & $Py -m pip install -r requirements.txt; if ($LASTEXITCODE) { exit 1 } }
        } else {
            & $Py -c "import pydantic, yaml, streamlit" 2>$null
            if ($LASTEXITCODE) { Write-Error "STUDIOOS_PYTHON lacks pydantic, PyYAML or streamlit; setup does not install into it."; exit 1 }
        }
        & $Py -m studioos.studio.main init; if ($LASTEXITCODE) { exit 1 }
        & $Py -m studioos.studio.main health; exit $LASTEXITCODE
    }
    "start" { $a = @("dashboard-start"); if ($Rest.Count -ge 1) { $a += @("--port", $Rest[0]) }; Invoke-Studio $a }
    "stop" { Invoke-Studio @("dashboard-stop") }
    "status" { Invoke-Studio @("dashboard-status") }
    "health" { Invoke-Studio @("health") }
    "backup" { Invoke-Studio @("backup") }
    "backup-list" { Invoke-Studio @("backup-list") }
    "backup-verify" { if ($Rest.Count -lt 1) { Write-Error "usage: backup-verify <id>"; exit 2 }; Invoke-Studio @("backup-verify", $Rest[0]) }
    "restore" {
        if ($Rest.Count -lt 1) { Write-Error "usage: restore <id>   (writes a NEW validated copy; replacing the live database is done with restore.bat replace-live)"; exit 2 }
        $answer = Read-Host "Type RESTORE to write a restored COPY of $($Rest[0]) (the live database stays as it is)"
        if ($answer -ne "RESTORE") { Write-Host "Cancelled. Nothing was changed."; exit 1 }
        Invoke-Studio @("restore", $Rest[0], "--yes")
    }
    "test" { & $Py -m pytest -q @Rest; exit $LASTEXITCODE }
    "check" { & $Py -c "import sys, sqlite3; print(sys.version); print('sqlite', sqlite3.sqlite_version)"; exit $LASTEXITCODE }
    default { Get-Help $MyInvocation.MyCommand.Path -Full; exit 0 }
}
