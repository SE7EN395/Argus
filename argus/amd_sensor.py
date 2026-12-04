"""Fast CPU temperature + package power via AMD Ryzen Master SDK (AMD-signed driver).

Windows' ACPI thermal zone only refreshes every ~3-8 s (CPU went 61 -> 98 C between two
updates in testing). The SDK reads the CPU's own telemetry (PM table), so we can sample
several times per second.

Only read-only methods are called. vtable slots were computed from the SDK headers
(MSVC layout) and are verified at start-up with known answers; if anything doesn't
match, the sensor refuses to run and the app falls back to the ACPI sensor.
Requires administrator rights.
"""
import ctypes
import os
import struct

SDK_BIN = r"C:\Program Files\AMD\RyzenMasterSDK\bin"

# IPlatform
P_INIT, P_UNINIT, P_GET_DEVMGR = 0, 1, 2
# IDeviceManager: first GetDevice slot (with (dtCPU=0, 0) both overloads give the CPU)
DM_GET_DEVICE = 2
# IDevice / ICPUEx (computed from ICPUEx.h; neighbours of 77 checked in _verify)
D_GET_NAME, D_GET_TYPE = 2, 7
C_GET_FAMILY = 19
C_GET_VDDCR_SOC = 43           # double&   -> ~0.6-1.3 V
C_GET_CURRENT_TEMPERATURE = 44  # deprecated -> returns 5
C_GET_CURRENT_CCD_COUNT = 75   # unsigned int& -> 1..16
C_GET_PM_TABLE = 77            # PMTable&

AOD_DEPRECATED = 5

# PMTable layout (MSVC x64): PowerMonitor union (192) | OCMode (4) +pad | EffectiveFreqData (40)
# | vector<VDDG> (24) | vector<uint> (24) | 11 doubles | vector<Pstate> (24)  = 400 bytes
OFF_PM = 0
OFF_FREQ = 200
OFF_DOUBLES = 288
D_TEMPERATURE = 3              # index among the doubles (dCPUVoltage, _1, dSocVoltage, dTemperature, ...)
OFF_VEC_A, OFF_VEC_B, OFF_VEC_C = 240, 264, 376
PMTABLE_SIZE = 400
PM_PPT_LIMIT, PM_PPT_VALUE, PM_CHTC_VALUE = 0, 1, 22   # floats inside PowerMonitor_Gen

_c_bool, _c_void_p, _c_int = ctypes.c_bool, ctypes.c_void_p, ctypes.c_int


def _vfunc(obj, slot, restype, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(_c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, _c_void_p, *argtypes)(vtbl[slot])
    return lambda *a: fn(obj, *a)


class AmdCpuSensor:
    def __init__(self):
        if not os.path.isdir(SDK_BIN):
            raise RuntimeError("AMD Ryzen Master SDK not installed")
        os.add_dll_directory(SDK_BIN)
        prev = os.getcwd()
        os.chdir(SDK_BIN)                  # SDK loads its driver relative to the DLLs
        try:
            plat_dll = ctypes.WinDLL(os.path.join(SDK_BIN, "Platform.dll"))
            plat_dll.GetPlatform.restype = _c_void_p
            self._plat = plat_dll.GetPlatform()
            if not _vfunc(self._plat, P_INIT, _c_bool, ctypes.c_char_p, _c_bool)(None, True):
                raise RuntimeError("Ryzen Master platform init failed")
            dm = _vfunc(self._plat, P_GET_DEVMGR, _c_void_p)()
            self._cpu = self._get_cpu(dm)
        finally:
            os.chdir(prev)
        self.name = ctypes.wstring_at(_vfunc(self._cpu, D_GET_NAME, _c_void_p)())
        self._verify_slots()
        self._pm = _vfunc(self._cpu, C_GET_PM_TABLE, _c_int, _c_void_p)
        # One buffer reused for every call (generous size; vectors start empty = zeroed).
        self._buf = ctypes.create_string_buffer(2048)
        self._init_buf()
        self._verify_table()

    @staticmethod
    def _get_cpu(dm):
        for slot in (DM_GET_DEVICE, DM_GET_DEVICE + 1):
            dev = _vfunc(dm, slot, _c_void_p, ctypes.c_ulong, ctypes.c_ulong)(0, 0)
            if dev and _vfunc(dev, D_GET_TYPE, _c_int)() == 0:
                return dev
        raise RuntimeError("CPU device not found")

    def _verify_slots(self):
        fam = ctypes.c_ulong()
        _vfunc(self._cpu, C_GET_FAMILY, _c_int, ctypes.POINTER(ctypes.c_ulong))(ctypes.byref(fam))
        soc = ctypes.c_double(-1)
        rc43 = _vfunc(self._cpu, C_GET_VDDCR_SOC, _c_int, ctypes.POINTER(ctypes.c_double))(ctypes.byref(soc))
        t = ctypes.c_double(-1)
        rc44 = _vfunc(self._cpu, C_GET_CURRENT_TEMPERATURE, _c_int, ctypes.POINTER(ctypes.c_double))(ctypes.byref(t))
        ccd = ctypes.c_uint(0)
        rc75 = _vfunc(self._cpu, C_GET_CURRENT_CCD_COUNT, _c_int, ctypes.POINTER(ctypes.c_uint))(ctypes.byref(ccd))
        self.checks = {"family": hex(fam.value), "soc_v": round(soc.value, 3), "rc43": rc43,
                       "rc44": rc44, "ccds": ccd.value, "rc75": rc75}
        # On current SDKs 43/44 report "deprecated" (data moved to the PM table); older ones
        # return the SoC voltage. Either answer proves the slot; slot 75 must return the CCD count.
        ok = (fam.value in (0x17, 0x19, 0x1A)
              and (rc43 == AOD_DEPRECATED or (rc43 == 0 and 0.5 < soc.value < 1.5))
              and rc44 == AOD_DEPRECATED and rc75 == 0 and 1 <= ccd.value <= 16)
        if not ok:
            raise RuntimeError(f"SDK layout check failed: {self.checks}")

    def _init_buf(self):
        ctypes.memset(self._buf, 0, ctypes.sizeof(self._buf))
        struct.pack_into("<11d", self._buf, OFF_DOUBLES, *([-1.0] * 11))

    def _verify_table(self):
        r = self.read()
        if r is None:
            raise RuntimeError("PM table read failed")
        # dTemperature and the PowerMonitor cHTC value are the same sensor: must agree.
        chtc = struct.unpack_from("<f", self._buf, OFF_PM + 4 * PM_CHTC_VALUE)[0]
        if abs(chtc - r["temp"]) > 3:
            raise RuntimeError(f"PM table layout mismatch (dTemperature {r['temp']} vs cHTC {chtc:.1f})")

    def read(self):
        """Returns {'temp': C, 'ppt': W, 'ppt_limit': W} or None."""
        if self._pm(ctypes.addressof(self._buf)) != 0:
            return None
        t = struct.unpack_from("<d", self._buf, OFF_DOUBLES + 8 * D_TEMPERATURE)[0]
        ppt_lim, ppt = struct.unpack_from("<2f", self._buf, OFF_PM)
        if not (5 < t < 125):
            return None
        return {"temp": round(t, 1), "ppt": round(ppt, 1), "ppt_limit": round(ppt_lim, 1)}

    def temperature(self):
        r = self.read()
        return r["temp"] if r else None

    def close(self):
        try:
            _vfunc(self._plat, P_UNINIT, _c_bool)()
        except Exception:
            pass
