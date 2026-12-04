"""Windows 11 Dynamic Refresh Rate (DRR) for the laptop's built-in screen.

Uses the documented CCD API: a display path with DISPLAYCONFIG_PATH_BOOST_REFRESH_RATE set
"automatically boosts the refresh rate between the virtual refresh rate
(DISPLAYCONFIG_PATH_TARGET_INFO.refreshRate) and the physical refresh rate (target mode
vSyncFreq)" - i.e. Settings > Display > "Dynamic refresh rate".
"""
import ctypes
import ctypes.wintypes as wt
import logging

log = logging.getLogger("argus")

QDC_ONLY_ACTIVE_PATHS = 0x2
QDC_VIRTUAL_REFRESH_RATE_AWARE = 0x40
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x20
SDC_VALIDATE = 0x40
SDC_APPLY = 0x80
SDC_SAVE_TO_DATABASE = 0x200
SDC_ALLOW_CHANGES = 0x400
SDC_VIRTUAL_REFRESH_RATE_AWARE = 0x20000
PATH_ACTIVE = 0x1
PATH_BOOST_REFRESH_RATE = 0x10
OUTPUT_INTERNAL = 0x80000000
MODE_TARGET = 2


class RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]

    def hz(self):
        return self.Numerator / self.Denominator if self.Denominator else 0.0


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]


class SOURCE_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("statusFlags", ctypes.c_uint32)]


class TARGET_INFO(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", ctypes.c_uint32), ("modeInfoIdx", ctypes.c_uint32),
                ("outputTechnology", ctypes.c_uint32), ("rotation", ctypes.c_uint32),
                ("scaling", ctypes.c_uint32), ("refreshRate", RATIONAL),
                ("scanLineOrdering", ctypes.c_uint32), ("targetAvailable", wt.BOOL),
                ("statusFlags", ctypes.c_uint32)]


class PATH_INFO(ctypes.Structure):
    _fields_ = [("sourceInfo", SOURCE_INFO), ("targetInfo", TARGET_INFO), ("flags", ctypes.c_uint32)]


class VIDEO_SIGNAL_INFO(ctypes.Structure):
    _fields_ = [("pixelRate", ctypes.c_uint64), ("hSyncFreq", RATIONAL), ("vSyncFreq", RATIONAL),
                ("activeSize", ctypes.c_uint32 * 2), ("totalSize", ctypes.c_uint32 * 2),
                ("videoStandard", ctypes.c_uint32), ("scanLineOrdering", ctypes.c_uint32)]


class MODE_UNION(ctypes.Union):
    _fields_ = [("targetVideoSignalInfo", VIDEO_SIGNAL_INFO), ("raw", ctypes.c_byte * 48)]


class MODE_INFO(ctypes.Structure):
    _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapterId", LUID),
                ("u", MODE_UNION)]


assert ctypes.sizeof(PATH_INFO) == 72 and ctypes.sizeof(MODE_INFO) == 64

_user32 = ctypes.WinDLL("user32")


def _query():
    flags = QDC_ONLY_ACTIVE_PATHS | QDC_VIRTUAL_REFRESH_RATE_AWARE
    for _ in range(3):
        np, nm = ctypes.c_uint32(), ctypes.c_uint32()
        if _user32.GetDisplayConfigBufferSizes(flags, ctypes.byref(np), ctypes.byref(nm)) != 0:
            return None
        paths, modes = (PATH_INFO * np.value)(), (MODE_INFO * nm.value)()
        rc = _user32.QueryDisplayConfig(flags, ctypes.byref(np), paths, ctypes.byref(nm), modes, None)
        if rc == 0:
            return paths, np.value, modes, nm.value
        if rc != 122:   # ERROR_INSUFFICIENT_BUFFER -> retry
            return None
    return None


def _internal(paths, n):
    for i in range(n):
        p = paths[i]
        if p.flags & PATH_ACTIVE and p.targetInfo.outputTechnology == OUTPUT_INTERNAL:
            return i
    return None


def state():
    """{'dynamic': bool, 'virtual_hz': float, 'physical_hz': float} for the built-in screen."""
    q = _query()
    if not q:
        return None
    paths, np_, modes, nm = q
    i = _internal(paths, np_)
    if i is None:
        return None
    p = paths[i]
    phys = None
    idx = p.targetInfo.modeInfoIdx
    if idx < nm and modes[idx].infoType == MODE_TARGET:
        phys = modes[idx].u.targetVideoSignalInfo.vSyncFreq.hz()
    return {"dynamic": bool(p.flags & PATH_BOOST_REFRESH_RATE),
            "virtual_hz": round(p.targetInfo.refreshRate.hz(), 2),
            "physical_hz": round(phys, 2) if phys else None}


def set_dynamic(on, low_hz=60, validate_only=False):
    """Turn DRR on (virtual low_hz, boosting to the panel's current physical rate) or off
    (fixed at the physical rate). Returns the Win32 result code (0 = success)."""
    q = _query()
    if not q:
        return -1
    paths, np_, modes, nm = q
    i = _internal(paths, np_)
    if i is None:
        return -2
    p = paths[i]
    idx = p.targetInfo.modeInfoIdx
    if idx >= nm or modes[idx].infoType != MODE_TARGET:
        return -3
    phys = modes[idx].u.targetVideoSignalInfo.vSyncFreq
    if on:
        p.flags |= PATH_BOOST_REFRESH_RATE
        p.targetInfo.refreshRate.Numerator, p.targetInfo.refreshRate.Denominator = int(low_hz), 1
    else:
        p.flags &= ~PATH_BOOST_REFRESH_RATE
        p.targetInfo.refreshRate.Numerator = phys.Numerator
        p.targetInfo.refreshRate.Denominator = phys.Denominator
    # ALLOW_CHANGES lets Windows adjust the exact timing it needs for DRR (without it the
    # request is rejected with ERROR_BAD_CONFIGURATION on this panel).
    flags = SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_VIRTUAL_REFRESH_RATE_AWARE | SDC_ALLOW_CHANGES | \
        (SDC_VALIDATE if validate_only else (SDC_APPLY | SDC_SAVE_TO_DATABASE))
    rc = _user32.SetDisplayConfig(np_, paths, nm, modes, flags)
    if not validate_only:
        log.info("dynamic refresh rate %s -> rc=%s, now %s", "on" if on else "off", rc, state())
    return rc
