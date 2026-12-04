"""Battery telemetry from Windows' battery driver (root\\wmi), no extra drivers."""
import logging
import time

import win32com.client

log = logging.getLogger("argus")


class BatteryInfo:
    """Create and use on one COM-initialised thread."""

    SLOW_REFRESH_S = 60

    def __init__(self):
        self._svc = win32com.client.Dispatch("WbemScripting.SWbemLocator").ConnectServer(".", "root\\wmi")
        self.design = self._one("SELECT DesignedCapacity FROM BatteryStaticData", "DesignedCapacity")
        self._slow = (None, None)       # (full-charge capacity, cycle count): change over weeks
        self._slow_t = 0.0

    def _one(self, query, field):
        try:
            for row in self._svc.ExecQuery(query):
                return getattr(row, field)
        except Exception:
            return None
        return None

    def read(self):
        st = None
        try:
            for row in self._svc.ExecQuery("SELECT * FROM BatteryStatus"):
                st = row
                break
        except Exception:
            log.exception("battery status failed")
        if st is None:
            return None
        if time.monotonic() - self._slow_t > self.SLOW_REFRESH_S or self._slow == (None, None):
            self._slow = (
                self._one("SELECT FullChargedCapacity FROM BatteryFullChargedCapacity", "FullChargedCapacity"),
                self._one("SELECT CycleCount FROM BatteryCycleCount", "CycleCount"))
            self._slow_t = time.monotonic()
        full, cycles = self._slow
        remaining = st.RemainingCapacity or 0
        online = bool(st.PowerOnline)
        discharge = (st.DischargeRate or 0) / 1000.0     # mW -> W
        charge = (st.ChargeRate or 0) / 1000.0
        pct = round(100 * remaining / full) if full else None
        info = {
            "percent": pct, "remaining_wh": round(remaining / 1000, 1),
            "full_wh": round(full / 1000, 1) if full else None,
            "design_wh": round(self.design / 1000, 1) if self.design else None,
            "health_pct": round(100 * full / self.design) if (full and self.design) else None,
            "cycles": cycles, "plugged": online, "charging": bool(st.Charging),
            "discharge_w": round(discharge, 1), "charge_w": round(charge, 1),
            "minutes_left": None, "minutes_to_full": None,
        }
        if not online and discharge > 0.5:
            info["minutes_left"] = round(remaining / 1000 / discharge * 60)
        if online and charge > 0.5 and full:
            info["minutes_to_full"] = round((full - remaining) / 1000 / charge * 60)
        return info
