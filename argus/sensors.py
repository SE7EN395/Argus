"""Temperature sources that work without a kernel driver.

CPU: ACPI thermal zone \\_TZ.THRM (the EC's CPU/system sensor, 1 C steps).
GPU: NVIDIA NVML. If the dGPU is unavailable, returns None.
"""
import ctypes
import logging
import os
import threading
import time
from collections import deque

import pythoncom
import win32com.client

try:
    import win32pdh
except ImportError:  # pragma: no cover
    win32pdh = None

# Plausible ceilings; anything above is an NVML glitch, not a reading.
GPU_MAX_W = 400.0
GPU_MAX_MHZ = 4000.0

log = logging.getLogger("argus")

try:
    import pynvml
except ImportError:  # pragma: no cover
    pynvml = None


def _sane_env():
    """Argus runs elevated: pynvml finds nvml.dll through %ProgramFiles% / the Windows directory, so make
    sure those come from the OS and not from a user-controlled environment."""
    try:
        k32 = ctypes.windll.kernel32
        buf = ctypes.create_unicode_buffer(520)
        if 0 < k32.GetWindowsDirectoryW(buf, 520) < 520:
            os.environ["WINDIR"] = os.environ["SystemRoot"] = buf.value
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, buf) == 0 and buf.value:  # CSIDL_PROGRAM_FILES
            os.environ["ProgramFiles"] = buf.value
    except Exception:
        log.debug("could not normalise the environment for NVML", exc_info=True)


def _plausible_w(w):
    return w if 0 < w <= GPU_MAX_W else None


class Sensors:
    """Create and use on the same (COM-initialised) thread."""

    NVML_RETRY_S = 30
    _PDH_PERF = r"\Processor Information(_Total)\% Processor Performance"
    _PDH_FREQ = r"\Processor Information(_Total)\Processor Frequency"
    PDH_MAX_FAILS = 5           # consecutive failed samples before PDH is given up for WMI
    _pdh_fails = 0
    WMI_RETRY_S = 5.0           # between attempts to (re)connect to WMI
    WMI_MAX_FAILS = 3           # consecutive failed queries before the connection is replaced
    _wmi = None
    _wmi_next_try = 0.0
    _wmi_fails = 0
    _wmi_down = False           # a connection attempt failed and none has succeeded since

    def __init__(self):
        self._wmi = None            # connected on first use: a failed attempt must not end the sensor thread
        self._gpu = None
        self._nvml_next_try = 0.0
        self.gpu_name = None
        self._pdh = None            # (query, perf counter, freq counter) once opened
        self._pdh_state = 0         # 0 = not tried, 1 = open, -1 = unavailable (use WMI)
        self._pdh_primed = False
        self._pdh_fails = 0

    def _query(self, wql):
        """Rows of a cimv2 query; none while WMI cannot be reached. A failing query raises, and a run of
        them replaces the connection."""
        now = time.monotonic()
        if self._wmi is None:
            if now < self._wmi_next_try:
                return []
            self._wmi_next_try = now + self.WMI_RETRY_S
            try:
                self._wmi = win32com.client.GetObject("winmgmts:root\\cimv2")
            except Exception as e:
                (log.debug if self._wmi_down else log.warning)("WMI connection failed, trying again: %s", e)
                self._wmi_down = True
                return []
            if self._wmi_down:
                log.info("WMI connected")
            self._wmi_down = False
            self._wmi_fails = 0
        try:
            rows = list(self._wmi.ExecQuery(wql))
        except Exception:
            self._wmi_fails += 1
            if self._wmi_fails >= self.WMI_MAX_FAILS and now >= self._wmi_next_try:
                self._wmi = None
            raise
        self._wmi_fails = 0
        return rows

    def cpu_temp(self):
        rows = self._query(
            "SELECT Name, HighPrecisionTemperature "
            "FROM Win32_PerfFormattedData_Counters_ThermalZoneInformation")
        best = None
        for z in rows:
            c = z.HighPrecisionTemperature / 10.0 - 273.15
            if z.Name.upper().endswith("THRM"):
                return round(c, 1)
            if 0 < c < 120:
                best = c if best is None else max(best, c)
        return None if best is None else round(best, 1)

    def gpu_temp(self):
        if pynvml is None:
            return None
        if self._gpu is None:
            if time.monotonic() < self._nvml_next_try:
                return None
            try:
                _sane_env()
                pynvml.nvmlInit()
                self._gpu = pynvml.nvmlDeviceGetHandleByIndex(0)
                name = pynvml.nvmlDeviceGetName(self._gpu)
                self.gpu_name = name.decode() if isinstance(name, bytes) else name
            except Exception:
                self._gpu = None
                self._nvml_next_try = time.monotonic() + self.NVML_RETRY_S
                return None
        try:
            return float(pynvml.nvmlDeviceGetTemperature(self._gpu, pynvml.NVML_TEMPERATURE_GPU))
        except Exception:
            self._gpu = None
            self._nvml_next_try = time.monotonic() + self.NVML_RETRY_S
            return None

    def _pdh_open(self):
        try:
            if win32pdh is None:
                raise RuntimeError("win32pdh not available")
            add = getattr(win32pdh, "AddEnglishCounter", None) or win32pdh.AddCounter
            q = win32pdh.OpenQuery()
            try:
                perf = add(q, self._PDH_PERF)
                freq = add(q, self._PDH_FREQ)
            except Exception:
                try:
                    win32pdh.CloseQuery(q)
                except Exception:
                    pass
                raise
            self._pdh = (q, perf, freq)
            self._pdh_state = 1
            self._pdh_primed = False
        except Exception as e:
            log.info("PDH CPU clock counters unavailable (%s); using WMI", e)
            self._pdh = None
            self._pdh_state = -1

    def cpu_mhz(self):
        """Actual running CPU clock in MHz: the base frequency Windows reports times the current
        performance percentage (can exceed 100 % while boosting). Same figure Task Manager shows.
        Uses a PDH query opened once (cheap); falls back to WMI if PDH is unavailable or fails."""
        if self._pdh_state == 0:
            self._pdh_open()
        if self._pdh_state == 1:
            try:
                q, perf, freq = self._pdh
                win32pdh.CollectQueryData(q)
                if not self._pdh_primed:        # rate counters need two collections
                    self._pdh_primed = True
                    return None
                f = win32pdh.GetFormattedCounterValue(freq, win32pdh.PDH_FMT_DOUBLE)[1]
                self.base_mhz = f or None
                pct = win32pdh.GetFormattedCounterValue(perf, win32pdh.PDH_FMT_DOUBLE)[1]
                self._pdh_fails = 0
                if f and pct:
                    return round(float(f) * float(pct) / 100.0)
                return None
            except Exception as e:
                # A single bad sample is normal (e.g. "negative denominator" when two collections land too close
                # together): skip it and keep the cheap counters. Only a run of failures means PDH is unusable.
                self._pdh_fails += 1
                if self._pdh_fails < self.PDH_MAX_FAILS:
                    log.debug("PDH CPU clock sample skipped (%s)", e)
                    return None
                log.info("PDH CPU clock read failed %d times in a row (%s); using WMI", self._pdh_fails, e)
                self._pdh_close()
                self._pdh_state = -1
        return self._cpu_mhz_wmi()

    def _pdh_close(self):
        if self._pdh is not None:
            try:
                win32pdh.CloseQuery(self._pdh[0])
            except Exception:
                pass
            self._pdh = None

    def _cpu_mhz_wmi(self):
        for r in self._query(
                "SELECT ProcessorFrequency, PercentProcessorPerformance "
                "FROM Win32_PerfFormattedData_Counters_ProcessorInformation WHERE Name='_Total'"):
            f, pct = r.ProcessorFrequency, r.PercentProcessorPerformance
            if f and pct:
                return round(float(f) * float(pct) / 100.0)
        return None

    def gpu_power(self):
        """GPU board power in watts, or None. Only call while the GPU is already awake."""
        if self._gpu is None or pynvml is None:
            return None
        try:
            return _plausible_w(pynvml.nvmlDeviceGetPowerUsage(self._gpu) / 1000.0)
        except Exception:
            return None

    def gpu_clock(self):
        """GPU graphics clock in MHz, or None. Only call while the GPU is already awake."""
        if self._gpu is None or pynvml is None:
            return None
        try:
            c = float(pynvml.nvmlDeviceGetClockInfo(self._gpu, pynvml.NVML_CLOCK_GRAPHICS))
            return c if 0 < c <= GPU_MAX_MHZ else None
        except Exception:
            return None

    def gpu_extra(self):
        """(power W, thermally throttled?, utilisation %) - only call while the GPU is awake (gaming)."""
        if self._gpu is None or pynvml is None:
            return None, None, None
        try:
            w = _plausible_w(pynvml.nvmlDeviceGetPowerUsage(self._gpu) / 1000.0)
        except Exception:
            w = None
        try:
            reasons = pynvml.nvmlDeviceGetCurrentClocksEventReasons(self._gpu)
            thermal = bool(reasons & (0x20 | 0x40 | 0x80))   # SW thermal, HW thermal, HW power brake
        except Exception:
            thermal = None
        try:
            util = float(pynvml.nvmlDeviceGetUtilizationRates(self._gpu).gpu)
        except Exception:
            util = None
        return w, thermal, util

    def close(self):
        # Called often by FastSensors to release the GPU handle; the PDH query is closed only by close_all().
        if self._gpu is not None and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
            self._gpu = None

    def close_all(self):
        self.close()
        self._pdh_close()
        self._pdh_state = 0


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", ctypes.c_ulong)]


class NoNvidiaGpu(RuntimeError):
    """Windows answered and lists no NVIDIA display adapter."""


class GpuPowerState:
    """Reads the NVIDIA GPU's device power state (D0 awake / D3 off) from Windows' device
    manager. Unlike NVML/nvidia-smi this does NOT wake the GPU."""

    def __init__(self):
        import uuid
        self._cm = ctypes.WinDLL("cfgmgr32")
        self._key = _DEVPROPKEY()
        raw = uuid.UUID("a45c254e-df1c-4efd-8020-67d146a850e0").bytes_le   # DEVPKEY_Device_PowerData
        ctypes.memmove(self._key.fmtid, raw, 16)
        self._key.pid = 32
        self.instance_id = None
        wmi = win32com.client.GetObject("winmgmts:root\\cimv2")
        for d in wmi.ExecQuery("SELECT PNPDeviceID, Name FROM Win32_PnPEntity WHERE PNPClass='Display'"):
            if "NVIDIA" in (d.Name or "").upper():
                self.instance_id = d.PNPDeviceID
        if not self.instance_id:
            raise NoNvidiaGpu("NVIDIA GPU not found")

    def awake(self):
        """True if the GPU is powered on (D0), False if asleep (D3), None if unknown."""
        devinst = ctypes.c_ulong()
        if self._cm.CM_Locate_DevNodeW(ctypes.byref(devinst), ctypes.c_wchar_p(self.instance_id), 0) != 0:
            return None
        buf = (ctypes.c_ubyte * 64)()
        size = ctypes.c_ulong(ctypes.sizeof(buf))
        ptype = ctypes.c_ulong()
        rc = self._cm.CM_Get_DevNode_PropertyW(devinst, ctypes.byref(self._key), ctypes.byref(ptype),
                                               buf, ctypes.byref(size), 0)
        if rc != 0 or size.value < 8:
            return None
        state = int.from_bytes(bytes(buf[4:8]), "little")   # DEVICE_POWER_STATE: 1 = D0, 4 = D3
        return state == 1


class FastSensors(threading.Thread):
    """Samples temperatures continuously on its own thread.

    CPU: AMD Ryzen Master SDK (live die temperature, ~5 reads/s) when available,
         otherwise the ACPI thermal zone (updates only every few seconds).
    GPU: NVML every 0.5 s while `watch_gpu` is set.
    """
    GPU_PERIOD_S = 0.5          # while gaming
    GPU_PASSIVE_PERIOD_S = 2.0  # desktop: only when the GPU is already awake
    ACPI_PERIOD_S = 0.5
    CPU_MHZ_PERIOD_S = 1.0      # running CPU clock (Windows performance counter)
    CPU_MHZ_ECONOMY_S = 3.0     # on battery, not gaming
    IDLE_PERIOD_S = 0.5         # AMD: cool, flat and not gaming -> ~1.5 reads/s instead of ~5
    IDLE_MAX_C = 65.0           # ...only while this far below the fan-curve / critical range
    IDLE_STABLE_N = 5           # ...after this many consecutive steady samples
    IDLE_TEMP_BAND_C = 2.0      # steady = temperature within this band over those samples
    IDLE_PPT_BAND_W = 8.0       # ...and package power within this band
    AMD_STALE_S = 3.0           # AMD sensor returning nothing this long: fall back to ACPI
    AMD_FIRST_RETRY_S = 20.0    # first attempt to bring the AMD sensor back after it was dropped
    AMD_RETRY_S = 45.0          # later attempts while still on ACPI
    GPS_RETRY_S = 60.0          # the GPU power-state check, if it could not start

    _gps_next_try = None        # when to try it again (None: it works, or there is no NVIDIA GPU)
    _gps_failed = False

    use_amd = True              # set False before start() on a processor the AMD sensor cannot read

    def __init__(self):
        super().__init__(name="fast-sensors", daemon=True)
        self.watch_gpu = False      # desktop "Read GPU temp" (passive: never wakes the GPU)
        self.gaming = False         # active: read every 0.5 s
        self.economy = False        # on battery & not gaming: ~1 reading per second
        self._stop_evt = threading.Event()
        self._lock = threading.Lock()
        self._latest = {"cpu": None, "cpu_t": 0.0, "ppt": None, "gpu": None, "gpu_t": 0.0,
                        "cpu_source": None, "gpu_name": None, "gpu_awake": None,
                        "cpu_mhz": None, "gpu_w": None, "gpu_mhz": None}
        self.ready = threading.Event()
        self._amd_none_t = None     # when the AMD sensor started returning nothing
        self._recent = deque(maxlen=self.IDLE_STABLE_N)   # (temp, ppt) of the latest AMD reads
        self._clock = time.monotonic        # injectable (tests); only used for retry scheduling
        self._reinit_evt = threading.Event()
        self._next_retry = None     # when to next try to create the AMD sensor (None: not on ACPI)
        self._retry_logged = False  # the first failure after a drop is logged at INFO, later ones at DEBUG

    def get(self):
        with self._lock:
            return dict(self._latest)

    def _set(self, **kw):
        with self._lock:
            self._latest.update(kw)

    def stop(self):
        self._stop_evt.set()
        self.join(3)

    def request_reinit(self):
        """Ask the sensor thread to close and re-create the AMD sensor on its next iteration (call after
        resume from sleep). Thread-safe, never blocks, never raises."""
        self._reinit_evt.set()

    def _make_amd(self):
        """Create the AMD Ryzen Master sensor (driver/SDK init and self-checks; raises on failure)."""
        from argus.amd_sensor import AmdCpuSensor
        return AmdCpuSensor()

    def _try_amd(self, why):
        """Try to create the AMD sensor. why: 'start', 'retry' or 'reinit'. Returns it, or None (on ACPI)."""
        try:
            new = self._make_amd()
        except Exception as e:
            if why == "start":
                log.warning("AMD sensor unavailable, using ACPI thermal zone: %s", e)
            elif why == "reinit":
                log.info("CPU sensor re-init after resume failed, using ACPI thermal zone: %s", e)
            elif not self._retry_logged:
                log.info("CPU sensor retry failed, staying on ACPI (further retries logged at debug): %s", e)
            else:
                log.debug("CPU sensor retry failed: %s", e)
            self._retry_logged = True
            self._set(cpu_source="ACPI")
            self._next_retry = self._clock() + (self.AMD_RETRY_S if why == "retry" else self.AMD_FIRST_RETRY_S)
            return None
        self._amd_none_t = None         # the 3 s no-data rule starts fresh
        self._recent.clear()
        self._next_retry = None
        self._retry_logged = False
        self._set(cpu_source="AMD")
        if why == "reinit":
            log.info("CPU sensor re-initialised after resume")
        elif why == "retry":
            log.info("CPU sensor recovered: AMD Ryzen Master SDK (%s)", getattr(new, "checks", None))
        else:
            log.info("CPU sensor: AMD Ryzen Master SDK (%s)", getattr(new, "checks", None))
        try:                            # publish the first AMD sample promptly
            r = new.read()
            if r:
                self._set(cpu=r["temp"], ppt=r["ppt"], cpu_t=time.monotonic())
        except Exception:
            log.debug("first AMD read after (re)creation failed", exc_info=True)
        return new

    def _service_amd(self, prev, amd):
        """Run after _read_cpu (so this iteration's ACPI sample is already published): handle a reinit request
        and the periodic retry. prev: the sensor before _read_cpu; amd: after it. Returns the sensor to use."""
        if not self.use_amd:
            self._reinit_evt.clear()
            return None
        try:
            if prev is not None and amd is None:            # just dropped by _read_cpu
                self._retry_logged = False
                self._next_retry = self._clock() + self.AMD_FIRST_RETRY_S
            if self._reinit_evt.is_set():
                self._reinit_evt.clear()
                if amd is not None:
                    try:
                        amd.close()
                    except Exception:
                        pass
                    amd = None
                self._amd_none_t = None
                return self._try_amd("reinit")
            if amd is None:
                if self._next_retry is None:
                    self._next_retry = self._clock() + self.AMD_FIRST_RETRY_S
                elif self._clock() >= self._next_retry:
                    return self._try_amd("retry")
        except Exception:
            log.exception("AMD recovery step failed")
        return amd

    def _start_amd(self):
        if self.use_amd:
            return self._try_amd("start")
        self._set(cpu_source="ACPI")
        return None

    def _drop_amd(self, amd):
        self._recent.clear()
        self._amd_none_t = None
        self._set(cpu_source="ACPI")
        try:
            amd.close()
        except Exception:
            pass

    def _read_cpu(self, amd, base):
        """One CPU reading. Returns the AMD sensor to keep using, or None once we are on ACPI (after an
        exception, or when the AMD sensor has returned nothing for AMD_STALE_S)."""
        if amd is not None:
            r = None
            try:
                r = amd.read()            # blocks ~180 ms
            except Exception:
                log.exception("AMD read failed; switching to ACPI")
                self._drop_amd(amd)
                amd = None
            else:
                now = time.monotonic()
                if r:
                    self._amd_none_t = None
                    self._set(cpu=r["temp"], ppt=r["ppt"], cpu_t=now)
                    self._recent.append((r["temp"], r["ppt"]))
                    return amd
                if self._amd_none_t is None:
                    self._amd_none_t = now
                elif now - self._amd_none_t > self.AMD_STALE_S:
                    log.warning("AMD sensor returned no data for %.0f s; switching to ACPI", self.AMD_STALE_S)
                    self._drop_amd(amd)
                    amd = None
        if amd is None:
            try:
                c = base.cpu_temp()
                if c is not None:
                    self._set(cpu=c, ppt=None, cpu_t=time.monotonic())
            except Exception:
                log.exception("ACPI read failed")
        return amd

    def _amd_pause(self):
        """Seconds to wait after an AMD read. Fast (20 ms) whenever anything is happening; slow only when
        not gaming and the last few readings are cool and steady (a rise is seen within one slow period)."""
        if self.gaming:
            return 0.02
        if self.economy:
            return 0.8
        r = self._recent
        if len(r) < r.maxlen:
            return 0.02
        temps = [t for t, _ in r]
        ppts = [w for _, w in r if w is not None]
        if max(temps) >= self.IDLE_MAX_C or max(temps) - min(temps) > self.IDLE_TEMP_BAND_C:
            return 0.02
        if ppts and max(ppts) - min(ppts) > self.IDLE_PPT_BAND_W:
            return 0.02
        return self.IDLE_PERIOD_S

    def _start_gps(self):
        """The GPU power-state check, or None. Retried later unless this PC has no NVIDIA GPU."""
        self._gps_next_try = None
        try:
            return GpuPowerState()
        except Exception as e:
            (log.debug if self._gps_failed else log.warning)("GPU power-state check unavailable: %s", e)
            self._gps_failed = True
            if not isinstance(e, NoNvidiaGpu):
                self._gps_next_try = self._clock() + self.GPS_RETRY_S
            return None

    def run(self):
        pythoncom.CoInitialize()
        base = Sensors()            # ACPI + NVML
        amd = self._start_amd()
        self._reinit_evt.clear()    # a resume signalled before we started is moot
        gps = self._start_gps()
        self.ready.set()
        next_gpu = 0.0
        next_mhz = 0.0
        try:
            while not self._stop_evt.is_set():
                t0 = time.monotonic()
                prev = amd
                amd = self._read_cpu(amd, base)
                amd = self._service_amd(prev, amd)
                if time.monotonic() >= next_mhz:
                    try:
                        self._set(cpu_mhz=base.cpu_mhz(), cpu_base_mhz=getattr(base, "base_mhz", None),
                                  cpu_mhz_t=time.monotonic())
                    except Exception:
                        log.debug("CPU clock read failed", exc_info=True)
                        self._set(cpu_mhz=None)
                    next_mhz = time.monotonic() + (self.CPU_MHZ_ECONOMY_S if (self.economy and not self.gaming)
                                                   else self.CPU_MHZ_PERIOD_S)
                if (self.gaming or self.watch_gpu) and time.monotonic() >= next_gpu:
                    if gps is None and self._gps_next_try is not None and self._clock() >= self._gps_next_try:
                        gps = self._start_gps()
                    awake = gps.awake() if gps else None
                    self._set(gpu_awake=awake)
                    if self.gaming:
                        g = base.gpu_temp()
                        gw, gthr, gutil = base.gpu_extra()
                        self._set(gpu=g, gpu_t=time.monotonic(), gpu_name=base.gpu_name,
                                  gpu_w=gw, gpu_thermal=gthr, gpu_util=gutil, gpu_mhz=base.gpu_clock())
                        next_gpu = time.monotonic() + self.GPU_PERIOD_S
                    else:
                        if awake is False:
                            # Asleep: don't wake it. Release our driver handle too.
                            base.close()
                            self._set(gpu=None, gpu_w=None, gpu_mhz=None)
                        else:
                            g = base.gpu_temp()
                            # Power and clock only while it is awake anyway (reading never wakes it then).
                            w, mhz = (base.gpu_power(), base.gpu_clock()) if (awake is True and g is not None)                                 else (None, None)
                            base.close()   # don't keep a handle that could hold it awake
                            self._set(gpu=g, gpu_t=time.monotonic(), gpu_name=base.gpu_name,
                                      gpu_w=w, gpu_mhz=mhz)
                        next_gpu = time.monotonic() + self.GPU_PASSIVE_PERIOD_S
                elif not (self.gaming or self.watch_gpu):
                    base.close()
                    self._set(gpu=None, gpu_awake=None, gpu_w=None, gpu_mhz=None)
                if amd is None:
                    self._stop_evt.wait(max(0.0, self.ACPI_PERIOD_S - (time.monotonic() - t0)))
                else:
                    self._stop_evt.wait(self._amd_pause())
        finally:
            if amd is not None:
                amd.close()
            base.close_all()
