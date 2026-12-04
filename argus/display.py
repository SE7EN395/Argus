"""Power source + internal-display refresh-rate helpers (no extra drivers)."""
import ctypes
import logging

import pywintypes
import win32api
import win32con
import win32com.client

log = logging.getLogger("argus")


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


def on_battery():
    s = _SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return False
    return s.ACLineStatus == 0


def battery_percent():
    s = _SYSTEM_POWER_STATUS()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s))
    return None if s.BatteryLifePercent == 255 else s.BatteryLifePercent


_INTERNAL_KEYS = None


def _internal_monitor_keys():
    """PnP ids (e.g. 'CMN1521') of internal panels, via WMI VideoOutputTechnology=INTERNAL."""
    global _INTERNAL_KEYS
    if _INTERNAL_KEYS:
        return _INTERNAL_KEYS
    keys = set()
    try:
        import pythoncom
        pythoncom.CoInitialize()  # safe to call on any thread
        wmi = win32com.client.Dispatch("WbemScripting.SWbemLocator").ConnectServer(".", "root\\wmi")
        for m in wmi.ExecQuery("SELECT InstanceName, VideoOutputTechnology FROM WmiMonitorConnectionParams"):
            if (m.VideoOutputTechnology or 0) & 0xFFFFFFFF == 0x80000000:
                parts = m.InstanceName.split("\\")
                if len(parts) >= 2:
                    keys.add(parts[1].upper())
    except Exception:
        log.exception("internal monitor query failed")
    _INTERNAL_KEYS = keys or None
    return keys


def internal_display():
    """Returns the GDI device name (e.g. '\\\\.\\DISPLAY1') of the laptop's built-in screen."""
    internal = _internal_monitor_keys()
    attached = []
    i = 0
    while True:
        try:
            dev = win32api.EnumDisplayDevices(None, i)
        except pywintypes.error:
            break
        i += 1
        if not dev.StateFlags & win32con.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP:
            continue
        attached.append(dev.DeviceName)
        try:
            mon = win32api.EnumDisplayDevices(dev.DeviceName, 0)
            if any(k in mon.DeviceID.upper() for k in internal):
                return dev.DeviceName
        except pywintypes.error:
            pass
    return attached[0] if len(attached) == 1 else None


def get_refresh(device):
    return win32api.EnumDisplaySettings(device, win32con.ENUM_CURRENT_SETTINGS).DisplayFrequency


def max_refresh(device):
    cur = win32api.EnumDisplaySettings(device, win32con.ENUM_CURRENT_SETTINGS)
    best, i = cur.DisplayFrequency, 0
    while True:
        try:
            m = win32api.EnumDisplaySettings(device, i)
        except pywintypes.error:
            break
        i += 1
        if m.PelsWidth == cur.PelsWidth and m.PelsHeight == cur.PelsHeight:
            best = max(best, m.DisplayFrequency)
    return best


def set_refresh(device, hz):
    """Change only the refresh rate; returns True on success."""
    dm = win32api.EnumDisplaySettings(device, win32con.ENUM_CURRENT_SETTINGS)
    if dm.DisplayFrequency == hz:
        return True
    dm.DisplayFrequency = hz
    dm.Fields = win32con.DM_DISPLAYFREQUENCY
    rc = win32api.ChangeDisplaySettingsEx(device, dm, win32con.CDS_UPDATEREGISTRY)
    if rc != win32con.DISP_CHANGE_SUCCESSFUL:
        log.warning("refresh change to %s Hz on %s failed rc=%s", hz, device, rc)
        return False
    log.info("refresh %s -> %s Hz", device, hz)
    return True
