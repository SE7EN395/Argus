# Installs Argus where only administrators can change it, and points the "run as administrator at logon"
# task at that copy. This closes the hole where anything running as your normal user could edit Argus's files
# (or the Python it runs on) and then get administrator rights through the task.
#
# What it does (run from an ELEVATED PowerShell, from this folder):
#   1. locks %ProgramFiles%\Argus: SYSTEM + Administrators full control, everyone else read-only
#   2. builds a new copy of the app and a private copy of your Python in %ProgramFiles%\Argus\next
#   3. checks that new copy: not writable by ordinary users, and every package imports under `python -I`
#   4. only then swaps it into %ProgramFiles%\Argus\app and \python (see install_swap.ps1). If any step
#      before this fails, the installed copy has not been touched
#   5. re-registers the "Argus" task to run the locked-down copy
# Your settings, history and logs stay in %APPDATA%\Argus. Nothing in your current folder is deleted.
#
# Re-run it after you change the code to update the installed copy (quit Argus from the tray first).
#   -DryRun   only report what would happen (works without admin rights; changes nothing)
#   -WithGpuBenchmark  also copy PyTorch (about 3 GB) so the GPU tab's "Test" button works from the installed copy.
#                      Without it the rest of Argus is unaffected; only that stability test is unavailable.
#   -PythonDir  the Python 3.12 to copy (default: the python folder next to this script, which the release ZIP
#               brings; otherwise the one found where python.org's installer registered it)
#   -Dest       where to install (default: %ProgramFiles%\Argus)
# To remove Argus again: uninstall.ps1
param(
    [switch]$DryRun,
    [switch]$WithGpuBenchmark,
    [string]$PythonDir = '',
    [string]$Dest = (Join-Path $env:ProgramFiles 'Argus')
)
$ErrorActionPreference = 'Stop'
function Find-Python312 {
    $bundled = Join-Path $PSScriptRoot 'python'                # the release ZIP brings its own
    if (Test-Path -LiteralPath (Join-Path $bundled 'pythonw.exe')) { return $bundled }
    $usual = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312'
    if (Test-Path -LiteralPath (Join-Path $usual 'pythonw.exe')) { return $usual }
    foreach ($hive in 'HKCU:', 'HKLM:') {                       # installed for you, or for all users
        $key = "$hive\Software\Python\PythonCore\3.12\InstallPath"
        $dir = (Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).'(default)'
        if ($dir -and (Test-Path -LiteralPath (Join-Path $dir 'pythonw.exe'))) { return $dir.TrimEnd('\') }
    }
    $usual
}
if (-not $PythonDir) { $PythonDir = Find-Python312 }
$src      = $PSScriptRoot
$bundle   = Join-Path $src 'python'
$bundled  = $PythonDir.TrimEnd('\') -ieq $bundle
$appDest  = Join-Path $Dest 'app'
$pyDest   = Join-Path $Dest 'python'
$nextDir  = Join-Path $Dest 'next'
$appNext  = Join-Path $nextDir 'app'
$pyNext   = Join-Path $nextDir 'python'
$untouched = 'The installed copy was not changed.'
. (Join-Path $PSScriptRoot 'install_swap.ps1')
$user     = "$env:USERDOMAIN\$env:USERNAME"
$isAdmin  = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
                [Security.Principal.WindowsBuiltInRole]::Administrator)

function Say($m)  { Write-Host $m }
function Step($m) { Write-Host "`n== $m" -ForegroundColor Cyan }
function Act($m)  { if ($DryRun) { Write-Host "[dry run] would: $m" -ForegroundColor DarkYellow } else { Write-Host $m } }

# ---- pre-flight ----
Step 'Checking'
foreach ($need in 'argus.pyw', 'argus\__init__.py', 'install_swap.ps1') {
    if (-not (Test-Path -LiteralPath (Join-Path $src $need))) { throw "Run this script from the Argus folder ($need not found in $src)." }
}
if (-not (Test-Path -LiteralPath (Join-Path $PythonDir 'pythonw.exe'))) { throw "Python 3.12 was not found in $PythonDir. Install it from python.org, or name its folder with -PythonDir." }
if ($src.TrimEnd('\') -ieq $appDest.TrimEnd('\')) { throw 'Run this from your working copy, not from the installed copy.' }
if (-not $isAdmin -and -not $DryRun) { throw 'Run this from an elevated PowerShell (Run as administrator), or add -DryRun to preview.' }
if (-not $isAdmin) { Write-Warning 'Not elevated: dry run only.' }
if ($DryRun) { Say 'Dry run: nothing will be changed.' }

function Test-ArgusRunning {
    [bool]@(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'argus\.pyw' })
}
if (Test-ArgusRunning) {
    $msg = 'Argus is running. Quit it from the tray icon first (that hands the fans back to the HP BIOS), then run this again.'
    if ($DryRun) { Write-Warning $msg } else { throw $msg }
}
Say "Source app     : $src"
Say "Source Python  : $PythonDir"
Say "Install to     : $Dest"

# ---- helper: find places an ordinary user could write to ----
function Get-UserWritable([string[]]$paths) {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $risky = @{ 'S-1-1-0' = 'Everyone'; 'S-1-5-11' = 'Authenticated Users'; 'S-1-5-32-545' = 'Users' }
    $risky[$me] = "the current user ($user)"
    $R = [Security.AccessControl.FileSystemRights]
    $write = [int]($R::WriteData -bor $R::AppendData -bor $R::Delete -bor $R::DeleteSubdirectoriesAndFiles -bor
                   $R::ChangePermissions -bor $R::TakeOwnership)
    foreach ($p in $paths) {
        if (-not (Test-Path -LiteralPath $p)) { continue }
        foreach ($ace in (Get-Acl -LiteralPath $p).Access) {
            if ($ace.AccessControlType -ne 'Allow') { continue }
            try { $sid = $ace.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { continue }
            if ($risky.ContainsKey($sid) -and (([int]$ace.FileSystemRights -band $write) -ne 0)) {
                "$p : $($risky[$sid]) has $($ace.FileSystemRights)"
            }
        }
    }
}

# ---- 1. lock ----
# First, so that nothing an ordinary user can change is ever copied into place or run from here.
Step '1. Locking the install folder (admins: full, everyone else: read-only)'
function Lock-Install {
    & icacls.exe $Dest /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed on the install folder. $untouched" }
    & icacls.exe "$Dest\*" /reset /T /C /Q | Out-Null           # every file and folder inherits from the locked root
    & icacls.exe $Dest /setowner '*S-1-5-32-544' /T /C /Q | Out-Null
}
if ($DryRun) {
    Act "icacls $Dest : remove inherited rights, SYSTEM + Administrators full, Users read/execute; owner = Administrators"
} else {
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    Undo-ArgusSwap $Dest                       # an earlier run that was cut off while moving folders
    Lock-Install
    Remove-ArgusDir $nextDir
}

# ---- 2. copy ----
Step '2. Building the new copy'
function Copy-Tree([string]$from, [string]$to, [string[]]$robocopyArgs) {
    if ($DryRun) { Act "copy $from -> $to"; return }
    New-Item -ItemType Directory -Force -Path $to | Out-Null
    & robocopy.exe $from $to /MIR /COPY:DAT /DCOPY:DAT /R:2 /W:1 /NFL /NDL /NJH /NJS /NP @robocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE) copying $from. $untouched" }
}
# The app: code and icon only (not tests, git data, session history, scratch files).
Copy-Tree $src $appNext @('/XD', '.git', '.github', 'docs', 'tests', '__pycache__', 'sessions', 'archive', 'backups', '.claude', $bundle,
                          '/XF', '*.pyc', '*.jsonl', '*.log', 'cpu_cap_results.txt', 'export_public.py', '.gitignore', '*.md')
# (A copy of this installer is not needed in the install, but harmless.)
# Python: your install, as a private copy that only admins can change.
Copy-Tree $PythonDir $pyNext @('/XD', '__pycache__', 'Doc', 'include', 'libs', 'site-packages', 'Scripts')
# (Doc = documentation, include/libs = C headers and import libraries, Scripts = pip and friends; none are needed
#  to run. Tcl/Tk stays: the GUI uses it. site-packages is built below with only what Argus needs.)
$deps = @('customtkinter', 'pywin32', 'psutil', 'nvidia-ml-py', 'pillow', 'pystray')
if (-not $WithGpuBenchmark -and -not $bundled -and (Test-Path -LiteralPath (Join-Path $pyDest 'Lib\site-packages\torch'))) {
    Say 'PyTorch is installed now, so the new copy gets it too.'
    $WithGpuBenchmark = $true
}
if ($WithGpuBenchmark) { $deps += 'torch' }
$pack = Join-Path $src 'tools\pack_deps.py'
$siteNext = Join-Path $pyNext 'Lib\site-packages'
if ($DryRun) {
    Act "copy only these packages (and what they need) into $siteNext : $($deps -join ', ')"
} else {
    # The ZIP's Python must only read its own packages, never ones installed for this user.
    $alone = @(); if ($bundled) { $alone = @('-I', '-B') }
    & (Join-Path $PythonDir 'python.exe') @alone $pack $siteNext @deps
    if ($LASTEXITCODE -ne 0) { throw "Could not copy the Python packages. $untouched" }
    Say 'Copied.'
}

# ---- 3. verify ----
Step '3. Checking the new copy'
if ($DryRun) {
    Act "check that ordinary users cannot write to $nextDir"
    Act "run $pyNext\python.exe -I and import customtkinter, win32api, win32event, win32security, pythoncom, win32com.client, psutil, pynvml, PIL, pystray and Argus's own modules"
} else {
    # Files from a downloaded ZIP carry Windows' 'from the internet' mark, which the copy keeps.
    Get-ChildItem -LiteralPath $nextDir -Recurse -File -Force | Unblock-File
    Lock-Install
    $bad = @(Get-UserWritable @($Dest, $nextDir, $appNext, $pyNext, (Join-Path $appNext 'argus.pyw'), (Join-Path $pyNext 'pythonw.exe')))
    foreach ($d in (Get-ChildItem -LiteralPath $nextDir -Directory -Recurse -Force -ErrorAction SilentlyContinue)) {
        $bad += Get-UserWritable @($d.FullName)
    }
    if ($bad) {
        $bad | Select-Object -First 20 | ForEach-Object { Write-Warning $_ }
        throw "The new copy is writable by non-admin users. $untouched"
    }
    Say 'No folder in the new copy is writable by non-admin users.'
    $code = @"
import os, sys
sys.path.insert(0, r'$appNext')
import customtkinter, win32api, win32event, win32security, pythoncom, win32com.client, psutil, pynvml, PIL, pystray
from argus import app, startup, gpu_curves, nvservice, amd_sensor, battery
for m in (customtkinter, win32api, psutil, app):
    assert os.path.normcase(m.__file__).startswith(os.path.normcase(r'$nextDir') + os.sep), m.__file__
print('ok', sys.version.split()[0])
"@
    # Python's error text must not stop the script by itself, or the explanation below is never shown.
    $ErrorActionPreference = 'Continue'
    $out = & (Join-Path $pyNext 'python.exe') -I -c $code 2>&1
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0 -or ($out | Select-Object -Last 1) -notmatch '^ok ') {
        $out | ForEach-Object { Write-Warning $_ }
        throw "The new copy failed its import check. $untouched"
    }
    Say "Import check passed (Python $(($out | Select-Object -Last 1) -replace '^ok ', ''))."
}

# ---- 4. swap ----
Step '4. Putting the new copy in place'
if ($DryRun) {
    Act "move $appNext and $pyNext to $appDest and $pyDest, putting the previous copy back if either cannot move"
} else {
    if (Test-ArgusRunning) { throw "Argus was started while the new copy was being built. Quit it and run this again. $untouched" }
    Invoke-ArgusSwap $Dest
    Say 'Installed.'
}

# ---- 5. task ----
Step '5. Registering the task'
$pyw    = Join-Path $pyDest 'pythonw.exe'
$py     = Join-Path $pyDest 'python.exe'
$script = Join-Path $appDest 'argus.pyw'
if ($DryRun) {
    Act "register task 'Argus' (Run with highest privileges, at logon of $user): $pyw -I `"$script`" --minimized"
} else {
    $action    = New-ScheduledTaskAction -Execute $pyw -Argument "-I `"$script`" --minimized" -WorkingDirectory $appDest
    $trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
    $trigger.Delay = 'PT10S'
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
    $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                 -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
    Register-ScheduledTask -TaskName 'Argus' -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description 'Argus: temperatures, fans, power and game boost' -Force | Out-Null
    Get-ScheduledTask -TaskName 'Argus' | Select-Object TaskName, State,
        @{n='RunLevel';e={$_.Principal.RunLevel}}, @{n='Runs';e={$_.Actions[0].Execute}}
}

# ---- 6. Start Menu shortcut with Argus's own taskbar identity (so "Pin to taskbar" pins Argus, not Python) ----
Step '6. Start Menu shortcut'
if ($DryRun) {
    Act "write the Start Menu shortcut 'Argus' (icon, installed launcher, same taskbar identity as the app)"
} else {
    try {
        $out = & $py -I (Join-Path $appDest 'argus\app_identity.py') make-shortcut 2>&1
        if ($LASTEXITCODE -ne 0) { throw ($out -join ' ') }
        Say ($out | Select-Object -First 1)
    } catch {
        Write-Warning "Could not write the Start Menu shortcut: $($_.Exception.Message). Argus itself is installed and works."
    }
}

# ---- shortcuts that still point at the old copy ----
Step 'Done'
$old = [regex]::Escape($src)
$lnkDirs = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('CommonDesktopDirectory'),
             [Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('CommonPrograms'),
             [Environment]::GetFolderPath('Startup'))
$sh = New-Object -ComObject WScript.Shell
$stale = foreach ($d in $lnkDirs) {
    if ($d -and (Test-Path -LiteralPath $d)) {
        Get-ChildItem -LiteralPath $d -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
            $l = $sh.CreateShortcut($_.FullName)
            if ("$($l.TargetPath) $($l.Arguments)" -match $old) { $_.FullName }
        }
    }
}
if ($stale) {
    Write-Warning 'These shortcuts still point at your old folder. They keep working (they ask the task to start the installed copy),'
    Write-Warning 'but you can repoint them to the installed argus.pyw to be tidy:'
    $stale | ForEach-Object { Write-Warning "  $_" }
}
if (-not $DryRun) { Say "`nArgus now runs from $Dest. Keep $src if you want Uninstall.cmd at hand." }
Say 'To update: quit Argus from its tray icon, get the newer version and run Install.cmd from it.'
if (-not $DryRun) { Say 'Start it with: schtasks /run /tn Argus   (or log off and on)' }
