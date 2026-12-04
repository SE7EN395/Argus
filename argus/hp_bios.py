"""HP OMEN/Victus BIOS fan interface via WMI (root\\wmi hpqBIntM).

Verified on Victus 15-fb3xxx:
  0x10 GetFanCount      -> data[0] = number of fans
  0x2D GetFanLevel      -> data[0], data[1] = fan levels (x100 RPM)
  0x2E SetFanLevel      <- [fan1, fan2]; level persists until changed.
                           0xFF = hand control back to BIOS, 0 = fan OFF.
  0x26 GetMaxFan        -> data[0] = 1 if max-fan mode is on
  0x27 SetMaxFan        <- [0|1]
  0x2F GetFanTable      -> BIOS fan curve
  0x1A SetFanMode       <- [0xFF, 0=Default, 1=Performance] (as logged by OMEN Gaming Hub)
Requires administrator rights.
"""
import logging
import threading

import pythoncom
import win32com.client

log = logging.getLogger("argus")

SIGN = [0x53, 0x45, 0x43, 0x55]  # "SECU"
COMMAND = 0x20008

GET_FAN_COUNT = 0x10
SET_FAN_MODE = 0x1A
GET_MAX_FAN = 0x26
SET_MAX_FAN = 0x27
GET_FAN_LEVEL = 0x2D
SET_FAN_LEVEL = 0x2E

LEVEL_BIOS_AUTO = 0xFF
LEVEL_MAX = 55  # ~5500 RPM; max-fan mode reads 54


class BiosError(RuntimeError):
    pass


class HpBios:
    """Not thread-safe across COM apartments: create and use on one thread."""

    def __init__(self):
        pythoncom.CoInitialize()
        loc = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        self._svc = loc.ConnectServer(".", "root\\wmi")
        instances = list(self._svc.ExecQuery("SELECT * FROM hpqBIntM"))
        if not instances:
            raise BiosError("HP BIOS WMI interface (hpqBIntM) not found")
        self._bios = instances[0]
        self._in_cls = self._svc.Get("hpqBDataIn")
        self._lock = threading.Lock()
        self._cache = None
        self._fast = False
        self._verify_fast_path()

    def _build_cache(self):
        """The WMI objects a call needs are created once: spawning and looking them up through late-bound
        COM on every call is most of a call's cost (about 15 ms). Only CommandType and hpqBData change."""
        inp = self._in_cls.SpawnInstance_()
        props = inp.Properties_
        props.Item("Sign").Value = SIGN
        props.Item("Command").Value = COMMAND
        props.Item("Size").Value = 128
        method = self._bios.Methods_.Item("hpqBIOSInt128")
        params = method.InParameters.SpawnInstance_()
        self._cache = (inp, props.Item("CommandType"), props.Item("hpqBData"),
                       params, params.Properties_.Item("InData"))

    def _exec(self, command_type, data):
        """Fast path: the cached WMI objects. Returns (rc, result list)."""
        if self._cache is None:
            self._build_cache()
        inp, p_type, p_data, params, p_in = self._cache
        p_type.Value = command_type
        p_data.Value = data
        p_in.Value = inp
        out = self._bios.ExecMethod_("hpqBIOSInt128", params)
        od = out.Properties_.Item("OutData").Value
        return od.Properties_.Item("rwReturnCode").Value, list(od.Properties_.Item("Data").Value or [])

    def _exec_plain(self, command_type, data):
        """The original, slower path: every object created fresh for each call."""
        inp = self._in_cls.SpawnInstance_()
        inp.Properties_.Item("Sign").Value = SIGN
        inp.Properties_.Item("Command").Value = COMMAND
        inp.Properties_.Item("CommandType").Value = command_type
        inp.Properties_.Item("Size").Value = 128
        inp.Properties_.Item("hpqBData").Value = data
        method = self._bios.Methods_.Item("hpqBIOSInt128")
        params = method.InParameters.SpawnInstance_()
        params.Properties_.Item("InData").Value = inp
        out = self._bios.ExecMethod_("hpqBIOSInt128", params)
        od = out.Properties_.Item("OutData").Value
        return od.Properties_.Item("rwReturnCode").Value, list(od.Properties_.Item("Data").Value or [])

    def _verify_fast_path(self):
        """Once at start: the cached path must give the same answers as the plain one, including when the
        same cached objects are REUSED for a different command (count, max-fan flag, count again; all
        read-only and stable). Any difference or error and the plain path is used for good."""
        try:
            ok = True
            for ct in (GET_FAN_COUNT, GET_MAX_FAN, GET_FAN_COUNT):
                plain = self._exec_plain(ct, [0] * 128)
                fast = self._exec(ct, [0] * 128)
                ok = ok and plain == fast and plain[0] == 0
            self._fast = ok
        except Exception:
            self._fast = False
        self._cache = None
        if not self._fast:
            log.warning("BIOS call cache disabled (self-check failed); using the plain path")

    def call(self, command_type, payload=()):
        data = [0] * 128
        for i, b in enumerate(payload):
            data[i] = int(b) & 0xFF
        with self._lock:
            try:
                rc, result = (self._exec if self._fast else self._exec_plain)(command_type, data)
            except Exception:
                self._cache = None            # rebuilt from scratch on the next call
                if not self._fast:
                    raise
                # The cached path failed: try the plain one once (all commands are safe to repeat). If that
                # works the cache is the problem, so it is switched off for good.
                rc, result = self._exec_plain(command_type, data)
                self._fast = False
                log.warning("BIOS call cache failed where the plain path works; cache disabled")
        if rc != 0:
            raise BiosError(f"BIOS call 0x{command_type:02X} failed, rc={rc}")
        return result

    def fan_count(self):
        return self.call(GET_FAN_COUNT)[0]

    def fan_levels(self):
        d = self.call(GET_FAN_LEVEL)
        return d[0], d[1]

    def set_fan_levels(self, fan1, fan2):
        self.call(SET_FAN_LEVEL, [fan1, fan2])

    def release_to_bios(self):
        self.call(SET_FAN_LEVEL, [LEVEL_BIOS_AUTO, LEVEL_BIOS_AUTO])

    def set_hp_mode(self, performance):
        """OMEN 'Performance' vs 'Default/Balanced' (thermal policy V0: {0xFF, 1|0}).
        Performance raises CPU/GPU power limits (how much depends on the model)."""
        self.call(SET_FAN_MODE, [0xFF, 1 if performance else 0])

    def max_fan(self):
        return bool(self.call(GET_MAX_FAN)[0])

    def set_max_fan(self, on):
        self.call(SET_MAX_FAN, [1 if on else 0])
