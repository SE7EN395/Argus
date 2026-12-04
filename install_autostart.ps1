# Registers "Argus" to start at logon with admin rights (no UAC prompt).
# Run once from an elevated PowerShell. Remove with: Unregister-ScheduledTask -TaskName "Argus"
#
# The task runs the script ELEVATED, so anything a normal (non-admin) process can modify - the script, its
# folder, the Python install - is a way to get admin rights. This script refuses to register the task when
# those are writable by non-admin users, unless you pass -Force.
param([switch]$Force)
$ErrorActionPreference = 'Stop'
$app    = $PSScriptRoot
$script = Join-Path $app 'argus.pyw'
$pyw    = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
$user   = "$env:USERDOMAIN\$env:USERNAME"

if (-not (Test-Path -LiteralPath $script -PathType Leaf)) { throw "argus.pyw not found next to this script: $script" }
if (-not (Test-Path -LiteralPath $pyw -PathType Leaf)) { throw "pythonw.exe not found: $pyw (edit `$pyw at the top of this script)" }

# --- pre-flight: is anything the elevated task will run writable by non-admins? ---
function Get-WritableByNonAdmin($path) {
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $risky = @{ 'S-1-1-0' = 'Everyone'; 'S-1-5-11' = 'Authenticated Users'; 'S-1-5-32-545' = 'Users' }
    $risky[$me] = "the current user ($user)"
    $R = [Security.AccessControl.FileSystemRights]
    $write = [int]($R::WriteData -bor $R::AppendData -bor $R::Delete -bor $R::DeleteSubdirectoriesAndFiles -bor
                   $R::ChangePermissions -bor $R::TakeOwnership)
    $found = @()
    foreach ($ace in (Get-Acl -LiteralPath $path).Access) {
        if ($ace.AccessControlType -ne 'Allow') { continue }
        try { $sid = $ace.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { continue }
        if ($risky.ContainsKey($sid) -and (([int]$ace.FileSystemRights -band $write) -ne 0)) {
            $found += "$path : $($risky[$sid]) has $($ace.FileSystemRights)"
        }
    }
    $found
}
$problems = @()
foreach ($p in @($script, $app, (Split-Path -Parent $pyw), $pyw)) { $problems += Get-WritableByNonAdmin $p }
if ($problems) {
    Write-Warning "SECURITY: these locations are writable by non-admin users, but Argus runs as administrator:"
    $problems | Sort-Object -Unique | ForEach-Object { Write-Warning "  $_" }
    Write-Warning "Anything running as you could replace them and then run as administrator at the next logon."
    Write-Warning "Fix: run install_secure.ps1 from an elevated PowerShell. It installs Argus and a private copy of Python"
    Write-Warning "to %ProgramFiles%\Argus with admin-only write access and registers the task for you."
    if (-not $Force) { throw "Refusing to register an elevated task over user-writable files. Re-run with -Force to accept the risk." }
    Write-Warning "-Force given: registering anyway."
}

# -I = isolated mode: ignores PYTHON* environment variables, the current directory and user site-packages.
# argus.pyw adds its own folder to sys.path.
$action    = New-ScheduledTaskAction -Execute $pyw -Argument "-I `"$script`" --minimized" -WorkingDirectory $app
$trigger   = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT10S'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable

Register-ScheduledTask -TaskName 'Argus' -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Description 'Argus: temperatures, fans, power and game boost' -Force | Out-Null
Get-ScheduledTask -TaskName 'Argus' | Select-Object TaskName, State,
    @{n='RunLevel';e={$_.Principal.RunLevel}}, @{n='Trigger';e={$_.Triggers[0].CimClass.CimClassName}}
