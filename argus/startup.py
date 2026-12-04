"""What has to happen before the window is loaded: a safe environment, the log, elevation and the single
instance. Importing this does nothing; argus.pyw calls it."""
import ctypes
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler

from argus.app_paths import LOG_PATH, _win_dir, system32


def harden_env():
    """This process runs elevated: don't trust a user-writable WINDIR/SystemRoot (DLL and tool lookups
    such as NVML's nvml.dll path derive from them). Called before anything that loads DLLs."""
    win = _win_dir("GetWindowsDirectoryW", r"C:\Windows")
    os.environ["WINDIR"] = win
    os.environ["SystemRoot"] = win


_REDIRECTION_TRUST_POLICY = 16      # PROCESS_MITIGATION_POLICY.ProcessRedirectionTrustPolicy


def block_untrusted_junctions():
    """This process runs elevated and writes into %APPDATA%\\Argus, which any program running as the user can
    change. Ask Windows not to follow a junction that was made without admin rights, so those writes cannot be
    redirected elsewhere. True when the protection is on (older Windows versions do not have it)."""
    try:
        flags = ctypes.c_uint32(1)                       # EnforceRedirectionTrust
        return bool(ctypes.windll.kernel32.SetProcessMitigationPolicy(
            _REDIRECTION_TRUST_POLICY, ctypes.byref(flags), ctypes.sizeof(flags)))
    except (AttributeError, OSError):
        return False


def setup_logging():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3,
                                                      encoding="utf-8")])


TASK_NAME = "Argus"
SHOW_EVENT = "Local\\ArgusShow"


def signal_running_instance():
    """If an instance is already running, ask it to show its window. Returns True if signalled."""
    import win32event
    try:
        ev = win32event.OpenEvent(0x0002, False, SHOW_EVENT)  # EVENT_MODIFY_STATE
    except Exception:
        return False
    try:
        win32event.SetEvent(ev)
    finally:
        try:
            import win32api
            win32api.CloseHandle(ev)
        except Exception:
            pass
    return True


def launch_via_task():
    """Start the elevated instance through the logon scheduled task (no UAC), then show it."""
    try:
        r = subprocess.run([os.path.join(system32(), "schtasks.exe"), "/run", "/tn", TASK_NAME],
                           capture_output=True, creationflags=0x08000000,  # CREATE_NO_WINDOW
                           timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        return False
    for _ in range(40):  # task starts with --minimized; pop the window once it's up
        time.sleep(0.25)
        if signal_running_instance():
            return True
    return True


def ensure_admin(script):
    """Carry on if elevated; else hand over to the elevated instance (or ask for elevation) and exit."""
    if ctypes.windll.shell32.IsUserAnAdmin():
        return
    if signal_running_instance():
        sys.exit(0)
    if launch_via_task():
        sys.exit(0)
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        exe = exe[:-10] + "pythonw.exe"
    params = "-I " + " ".join(f'"{a}"' for a in [script] + sys.argv[1:])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    sys.exit(0 if rc > 32 else 1)


def single_instance():
    import pywintypes, win32api, win32event, win32security, winerror
    handle = win32event.CreateMutex(None, False, "Global\\ArgusMutex")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        if not signal_running_instance():
            ctypes.windll.user32.MessageBoxW(None, "Argus is already running "
                                             "(check the system tray).", "Argus", 0x40)
        sys.exit(0)
    # Event a non-elevated launcher (the shortcut) can set to bring our window up.
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        "D:(A;;0x1F0003;;;SY)(A;;0x1F0003;;;BA)(A;;0x100002;;;AU)", win32security.SDDL_REVISION_1)
    show_event = win32event.CreateEvent(sa, False, False, SHOW_EVENT)
    return handle, show_event
