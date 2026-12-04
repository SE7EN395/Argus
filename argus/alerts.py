"""Alert rules with sustain times and per-type rate limiting."""
import time

REPEAT_S = 600          # same alert type at most every 10 minutes

# kind: (title, severity)
KINDS = {
    "cpu_limit": ("CPU at its temperature limit", "warning"),
    "gpu_hot": ("GPU running hot", "warning"),
    "fans_stopped": ("Fans not spinning while hot", "critical"),
    "fan_dropout": ("Fan control interrupted", "warning"),
    "sensor": ("Temperature sensor problem", "warning"),
    "heat_guard": ("Heat guard is limiting the CPU", "warning"),
    "heat_guard_why": ("What is heating the CPU", "info"),
}


class AlertMonitor:
    CPU_ON, CPU_SUSTAIN = 95, 20        # smoothed C, seconds
    GPU_ON, GPU_SUSTAIN = 87, 20
    STOP_TEMP, STOP_SUSTAIN = 80, 10
    SENSOR_SUSTAIN = 5                  # seconds without a CPU reading while we are in control
    SENSOR_GRACE = 30                   # `controlling` may drop out this long before the alert is due

    def __init__(self):
        self._since = {}
        self._last_fired = {}
        self.enabled = True
        self._last_ctl = -1e9           # last time `controlling` was true

    def _sustained(self, key, cond, need, now):
        if not cond:
            self._since.pop(key, None)
            return False
        start = self._since.setdefault(key, now)
        return now - start >= need

    def _fire(self, kind, message, now, out):
        if now - self._last_fired.get(kind, -1e9) < REPEAT_S:
            return
        self._last_fired[kind] = now
        title, sev = KINDS[kind]
        out.append({"kind": kind, "title": title, "message": message, "severity": sev,
                    "time": time.strftime("%H:%M:%S")})

    def check(self, ctrl_temp=None, cpu=None, gpu=None, fan1=None, fan2=None,
              controlling=False, cpu_source=None):
        """Call every tick. Returns a list of new alerts (dicts)."""
        if not self.enabled:
            return []
        now = time.monotonic()
        out = []
        if self._sustained("cpu", (ctrl_temp or 0) >= self.CPU_ON and cpu is not None
                           and cpu >= self.CPU_ON - 3, self.CPU_SUSTAIN, now):
            self._fire("cpu_limit", f"CPU has stayed around {cpu:.0f} °C for over {self.CPU_SUSTAIN} s. "
                       "This is the CPU's normal boost limit and is expected under heavy load; the fans "
                       "are already at full speed. Only if it stays this hot for a long time, consider a "
                       "cooling pad or lower CPU settings.", now, out)
        if self._sustained("gpu", (gpu or 0) >= self.GPU_ON, self.GPU_SUSTAIN, now):
            self._fire("gpu_hot", f"GPU has stayed at {gpu:.0f} °C for over {self.GPU_SUSTAIN} s.", now, out)
        hot = (ctrl_temp or 0) >= self.STOP_TEMP
        stopped = fan1 is not None and fan2 is not None and fan1 == 0 and fan2 == 0
        if self._sustained("stop", hot and stopped, self.STOP_SUSTAIN, now):
            self._fire("fans_stopped", f"Temperature is {ctrl_temp:.0f} °C but both fans read 0 RPM.", now, out)
        # The controller hands the fans back to the BIOS a few seconds after the sensor drops out, so
        # `controlling` goes false while the temperature is still unreadable: keep counting for a grace
        # period after it was last true.
        if controlling:
            self._last_ctl = now
        recently = controlling or now - self._last_ctl <= self.SENSOR_GRACE
        if self._sustained("sensor", recently and cpu is None, self.SENSOR_SUSTAIN, now):
            self._fire("sensor", "Argus can't read the CPU temperature, so the fans have been handed back to the HP BIOS "
                       "until it recovers.", now, out)
        return out

    def external(self, kind, message):
        """For events detected elsewhere (e.g. the BIOS fan watchdog)."""
        if not self.enabled:
            return []
        out = []
        self._fire(kind, message, time.monotonic(), out)
        return out
