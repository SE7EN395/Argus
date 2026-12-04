"""Running Windows' own command-line tools safely."""
import logging
import ctypes
import os
import subprocess

from argus.control_constants import NO_WINDOW, SUBPROC_TIMEOUT_S

log = logging.getLogger("argus")


def _system32():
    """The real System32 folder from the OS (not from environment variables a user could change)."""
    try:
        buf = ctypes.create_unicode_buffer(260)
        n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
        if 0 < n < 260:
            return buf.value
    except Exception:
        pass
    return r"C:\Windows\System32"


def _explorer():
    try:
        buf = ctypes.create_unicode_buffer(260)
        n = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buf, 260)
        if 0 < n < 260:
            return os.path.join(buf.value, "explorer.exe")
    except Exception:
        pass
    return r"C:\Windows\explorer.exe"


def open_in_shell(target):
    """Open a file, folder or shell: address through the desktop's Explorer, which is not elevated, so the
    program that opens it does not run as administrator. Raises OSError when it cannot be started."""
    if not target.startswith("shell:") and not os.path.exists(target):
        raise FileNotFoundError(target)
    subprocess.Popen([_explorer(), target])


def run_system_tool(exe, args, timeout=SUBPROC_TIMEOUT_S):
    """Run a Windows tool from System32 with a timeout. Returns the CompletedProcess, or None when the
    tool could not be run or timed out (callers treat that as 'failed', never as 'nothing to do')."""
    try:
        return subprocess.run([os.path.join(_system32(), exe)] + [str(a) for a in args], capture_output=True,
                              text=True, errors="replace", creationflags=NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.error("%s timed out after %s s", exe, timeout)
    except OSError:
        log.exception("%s could not be run", exe)
    return None
