# Installs or updates the (admin-only) copy of Argus from this folder. Install.cmd runs it with a double-click.
#
#   .\update.ps1                      copy the current code to %ProgramFiles%\Argus and start Argus again
#   .\update.ps1 -NoStart             update only; do not start Argus afterwards
#   .\update.ps1 -WithGpuBenchmark    also include PyTorch so the GPU tab's Test button works (about 3 GB)
#   .\update.ps1 -DryRun              show what would happen; changes nothing, needs no admin rights
#   .\update.ps1 -PythonDir <folder>  copy the Python 3.12 in this folder instead of the one found
#
# Before running: quit Argus from its tray icon (that hands the fans back to the HP BIOS).
# It asks for administrator approval itself (one UAC prompt) and does the real work in install_secure.ps1,
# which builds and checks the new copy before it replaces the installed one.
param(
    [switch]$NoStart,
    [switch]$WithGpuBenchmark,
    [switch]$DryRun,
    [string]$PythonDir = '',
    [switch]$Elevated      # set by this script when it relaunches itself as administrator
)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
               [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin -and -not $DryRun) {
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Elevated')
    if ($NoStart)          { $argList += '-NoStart' }
    if ($WithGpuBenchmark) { $argList += '-WithGpuBenchmark' }
    if ($PythonDir)        { $argList += @('-PythonDir', "`"$($PythonDir.TrimEnd('\'))`"") }
    Write-Host 'Asking for administrator approval (one UAC prompt)...'
    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait -PassThru
    exit $p.ExitCode
}

$code = 0
try {
    $params = @{}
    if ($DryRun)           { $params['DryRun'] = $true }
    if ($WithGpuBenchmark) { $params['WithGpuBenchmark'] = $true }
    if ($PythonDir)        { $params['PythonDir'] = $PythonDir }
    & (Join-Path $here 'install_secure.ps1') @params

    if (-not $DryRun -and -not $NoStart) {
        Write-Host "`nStarting Argus..."
        & schtasks.exe /run /tn Argus | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'The update worked, but starting the task failed. Start it with: schtasks /run /tn Argus' }
        Write-Host 'Argus is starting (it opens in the tray).'
    }
    Write-Host "`nFinished. Argus is installed."
} catch {
    Write-Host "`nInstall FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Read the message above before starting Argus: it says whether the installed copy changed.' -ForegroundColor Red
    $code = 1
}
if ($Elevated) { Read-Host "`nPress Enter to close this window" | Out-Null }   # keep the window open so you can read it
exit $code
