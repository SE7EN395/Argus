"""Keep Argus responsive when something else (an installer, a compressor) uses every core.

Argus controls the fans, so it must keep ticking while the CPU is flat out. ABOVE_NORMAL puts it ahead of
ordinary programs without competing with games for the top spot (HIGH would).
"""
import ctypes
import logging
import os

log = logging.getLogger("argus")

ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def raise_priority():
    """Returns True if the priority was raised. A no-op under ARGUS_DRY_RUN=1 (tests)."""
    if os.environ.get("ARGUS_DRY_RUN") == "1":
        return False
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        ok = bool(k32.SetPriorityClass(k32.GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS))
        if ok:
            log.info("process priority: above normal")
        else:
            log.warning("could not raise the process priority (error %d)", ctypes.GetLastError())
        return ok
    except Exception:
        log.exception("raise_priority failed")
        return False


THREAD_POWER_THROTTLING = 3         # THREAD_INFORMATION_CLASS: ThreadPowerThrottling


def set_eco_this_thread(on):
    """Windows 11 "efficiency mode" (EcoQoS) for the CALLING thread only. Used on the UI thread while the window
    is in the tray. Never process-wide: the control loop, the sensor thread and the watchdog must keep full
    speed so a sudden heat spike is handled at once. Returns True if applied. No-op under ARGUS_DRY_RUN=1."""
    if os.environ.get("ARGUS_DRY_RUN") == "1":
        return False
    try:
        class State(ctypes.Structure):
            _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong), ("StateMask", ctypes.c_ulong)]
        k32 = ctypes.windll.kernel32
        k32.GetCurrentThread.restype = ctypes.c_void_p
        k32.SetThreadInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        st = State(1, 1, 1 if on else 0)               # version 1, control EXECUTION_SPEED, enable/disable
        return bool(k32.SetThreadInformation(k32.GetCurrentThread(), THREAD_POWER_THROTTLING,
                                             ctypes.byref(st), ctypes.sizeof(st)))
    except Exception:
        log.exception("set_eco_this_thread failed")
        return False
