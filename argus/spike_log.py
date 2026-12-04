"""Diagnostics: write the CPU die temperature, package power and clock to the log around two events, so a
"temperature spike when I open Argus" can be told apart from real heat and from a sensor artefact.

  * the window being shown or hidden (with a short summary ten seconds after each show), and
  * any quick temperature jump (a big rise within a few seconds), whatever the window is doing; the line is
    written a few seconds after the jump starts so it carries the peak temperature, power and clock.

Real heat has power behind it (package watts rise with the temperature); a spike with flat watts is a
sensor or boost artefact. Pure logic, no threads, never raises. Fed from the UI poll with the controller's
published state.
"""
from collections import deque


class SpikeLog:
    JUMP_C = 12.0            # a rise this big...
    WINDOW_S = 3.0           # ...within this many seconds counts as a jump
    HOT_C = 90.0             # a jump that ends at or above this is flagged HOT
    QUIET_S = 15.0           # at most one jump line per this many seconds
    SHOW_SUMMARY_S = 10.0    # summary this long after the window is shown

    def __init__(self):
        self._hist = deque()          # (t, cpu, ppt, mhz) samples, newest last
        self._last_sample_t = None
        self._visible = None
        self._last_jump_log = -1e9
        self._pending = None          # a detected jump whose peak is still being tracked
        self._shown_at = None         # monotonic time of the last show, while its summary is pending
        self._shown_start = None      # (cpu, ppt, mhz) when it was shown
        self._shown_max = None        # [cpu, ppt, mhz] maxima since it was shown
        self._shown_visible_all = True

    @staticmethod
    def _f(v, nd=0):
        return "?" if v is None else f"{v:.{nd}f}"

    def _snapshot(self, cpu, ppt, mhz):
        return f"cpu={self._f(cpu, 1)} C ppt={self._f(ppt, 1)} W clock={self._f(mhz)} MHz"

    def update(self, now, st, visible):
        """now: monotonic seconds; st: the controller's state dict; visible: is the window on screen.
        Returns a list of log lines (usually empty)."""
        try:
            return self._update(now, st or {}, bool(visible))
        except Exception:
            return []

    def _update(self, now, st, visible):
        lines = []
        cpu, ppt, mhz = st.get("cpu"), st.get("ppt"), st.get("cpu_mhz")
        # window transitions
        if self._visible is None:
            self._visible = visible
        elif visible != self._visible:
            self._visible = visible
            if visible:
                lines.append(f"window shown: {self._snapshot(cpu, ppt, mhz)}")
                self._shown_at, self._shown_start = now, (cpu, ppt, mhz)
                self._shown_max = [cpu, ppt, mhz]
                self._shown_visible_all = True
            else:
                lines.append(f"window hidden: {self._snapshot(cpu, ppt, mhz)}")
        # only take a sample when the controller published a new one
        t = st.get("t")
        if t is not None and t != self._last_sample_t and cpu is not None:
            self._last_sample_t = t
            self._hist.append((now, cpu, ppt, mhz))
            while self._hist and now - self._hist[0][0] > self.WINDOW_S:
                self._hist.popleft()
            if self._shown_max is not None:
                for i, v in enumerate((cpu, ppt, mhz)):
                    if v is not None and (self._shown_max[i] is None or v > self._shown_max[i]):
                        self._shown_max[i] = v
            if self._pending is not None:
                pd = self._pending
                pd["cpu_max"] = max(pd["cpu_max"], cpu)
                if ppt is not None:
                    pd["ppt_max"] = ppt if pd["ppt_max"] is None else max(pd["ppt_max"], ppt)
                if mhz is not None:
                    pd["mhz_max"] = mhz if pd["mhz_max"] is None else max(pd["mhz_max"], mhz)
            else:
                low = min(h[1] for h in self._hist)
                if cpu - low >= self.JUMP_C and now - self._last_jump_log >= self.QUIET_S:
                    plow = min((h[2] for h in self._hist if h[2] is not None), default=None)
                    pmax = max((h[2] for h in self._hist if h[2] is not None), default=None)
                    mmax = max((h[3] for h in self._hist if h[3] is not None), default=None)
                    self._pending = {"t0": now, "low": low, "cpu_max": cpu, "ppt_lo": plow, "ppt_max": pmax,
                                     "mhz_max": mmax,
                                     "window": ("visible (shown %.0f s ago)" % (now - self._shown_at)
                                                if visible and self._shown_at is not None
                                                else "visible" if visible else "hidden")}
        # a detected jump is written after WINDOW_S more seconds, so the line carries the real peak
        if self._pending is not None and now - self._pending["t0"] >= self.WINDOW_S:
            pd, self._pending = self._pending, None
            self._last_jump_log = now
            lines.append(f"temp jump{' HOT' if pd['cpu_max'] >= self.HOT_C else ''}: cpu {pd['low']:.1f} -> peak "
                         f"{pd['cpu_max']:.1f} C, ppt {self._f(pd['ppt_lo'], 1)} -> max {self._f(pd['ppt_max'], 1)} W, "
                         f"clock max {self._f(pd['mhz_max'])} MHz, window={pd['window']} when it started")
        if not visible:
            self._shown_visible_all = False
        # summary a while after a show
        if self._shown_at is not None and now - self._shown_at >= self.SHOW_SUMMARY_S:
            s, m = self._shown_start, self._shown_max
            lines.append(f"after window shown ({self.SHOW_SUMMARY_S:.0f} s): cpu {self._f(s[0], 1)} -> max {self._f(m[0], 1)} C, "
                         f"ppt {self._f(s[1], 1)} -> max {self._f(m[1], 1)} W, clock {self._f(s[2])} -> max {self._f(m[2])} MHz"
                         f"{'' if self._shown_visible_all else ' (window was hidden again in between)'}")
            self._shown_at = self._shown_start = self._shown_max = None
        return lines
