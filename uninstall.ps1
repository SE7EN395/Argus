# Removes the installed copy of Argus: its logon task, its Start Menu shortcut and %ProgramFiles%\Argus.
# Your settings, history and logs in %APPDATA%\Argus are kept; delete that folder yourself if you want them gone.
#
#   powershell -ExecutionPolicy Bypass -File .\uninstall.ps1            remove Argus
#   powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 -DryRun    show what would happen; changes nothing
#
# Quit Argus from its tray icon first: quitting is what hands the fans back to the HP BIOS and puts the Windows
# power settings and NVIDIA's service back. This script never ends Argus itself.
#   -Force    remove even if Argus left something to put back (see the message it prints)
#   -Dest     where Argus was installed (default: %ProgramFiles%\Argus)
#   -DataDir  Argus's data folder (default: %APPDATA%\Argus)
param(
    [switch]$DryRun,
    [switch]$Force,
    [string]$Dest = (Join-Path $env:ProgramFiles 'Argus'),
    [string]$DataDir = (Join-Path $env:APPDATA 'Argus'),
    [switch]$Elevated      # set by this script when it relaunches itself as administrator
)
$ErrorActionPreference = 'Stop'
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
               [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin -and -not $DryRun) {
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Elevated',
                 '-Dest', "`"$($Dest.TrimEnd('\'))`"", '-DataDir', "`"$($DataDir.TrimEnd('\'))`"")
    if ($Force) { $argList += '-Force' }
    Write-Host 'Asking for administrator approval (one UAC prompt)...'
    $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $argList -Verb RunAs -Wait -PassThru
    exit $p.ExitCode
}

function Act($what, [scriptblock]$do) {
    if ($DryRun) { Write-Host "[dry run] would: $what" -ForegroundColor DarkYellow } else { Write-Host $what; & $do }
}
function Test-Under([string]$text, [string]$folder) {
    $text -and $text.Replace('"', '').IndexOf($folder.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0
}

$code = 0
try {
    $running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
                 Where-Object { $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'argus\.pyw' })
    if ($running) {
        $msg = 'Argus is running. Quit it from the tray icon first, then run this again.'
        if ($DryRun) { Write-Warning $msg } else { throw $msg }
    }

    # Only ever delete a folder that holds nothing but what the installer puts there.
    if (Test-Path -LiteralPath $Dest) {
        $foreign = @(Get-ChildItem -LiteralPath $Dest -Force |
                     Where-Object { @('app', 'python', 'next', 'old', 'swapping') -notcontains $_.Name })
        if ($foreign) { throw "$Dest holds files the installer did not put there ($($foreign[0].Name)). Nothing was removed." }
    }

    # A clean quit removes these files. One that is left means a setting is still changed.
    $left = @()
    foreach ($pair in @(@('cpu_cap_restore.txt', 'a CPU clock cap'), @('max_state_restore.txt', 'the maximum processor state or boost mode'),
                        @('nvidia_service_stopped.flag', "NVIDIA's display service"))) {
        if (Test-Path -LiteralPath (Join-Path $DataDir $pair[0])) { $left += $pair[1] }
    }
    $lowered = Join-Path $DataDir 'lowered_refresh.txt'
    if ((Test-Path -LiteralPath $lowered) -and "$(Get-Content -LiteralPath $lowered -TotalCount 1)".Trim() -match '^[1-9]') {
        $left += 'the screen refresh rate'
    }
    if ($left -and -not $running) {
        $msg = "Argus has not put back: $($left -join ', '). Start Argus, quit it from the tray icon and run this again " +
               '(or use -Force to remove it anyway).'
        if ($DryRun -or $Force) { Write-Warning $msg } else { throw $msg }
    }

    $task = Get-ScheduledTask -TaskName 'Argus' -ErrorAction SilentlyContinue
    if ($task) {
        $command = "$($task.Actions[0].Execute) $($task.Actions[0].Arguments)"
        if ((Test-Under $command $Dest) -or (Test-Under $command $PSScriptRoot)) {
            Act "remove the logon task 'Argus'" { Unregister-ScheduledTask -TaskName 'Argus' -Confirm:$false }
        } else {
            Write-Warning "The task 'Argus' runs something else, so it was left alone: $command"
        }
    }

    $lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Argus.lnk'
    if (Test-Path -LiteralPath $lnk) {
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $points = "$($s.TargetPath) $($s.Arguments)"
        if ((Test-Under $points $Dest) -or (Test-Under $points $PSScriptRoot)) {
            Act "remove the Start Menu shortcut" { Remove-Item -LiteralPath $lnk -Force }
        } else {
            Write-Warning "The shortcut $lnk points somewhere else, so it was left alone."
        }
    }

    if (Test-Path -LiteralPath $Dest) {
        Act "delete $Dest" { Remove-Item -LiteralPath $Dest -Recurse -Force }
    } else {
        Write-Host "Nothing is installed in $Dest."
    }

    if ($DryRun) { Write-Host "`nDry run: nothing was changed." }
    else { Write-Host "`nArgus is removed." }
    Write-Host "Your settings, history and logs are still in $DataDir."
    Write-Host 'If you saved a custom GPU curve, it stays in your MSI Afterburner profiles.'
} catch {
    Write-Host "`nUninstall FAILED: $($_.Exception.Message)" -ForegroundColor Red
    $code = 1
}
if ($Elevated) { Read-Host "`nPress Enter to close this window" | Out-Null }
exit $code
