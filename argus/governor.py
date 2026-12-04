"""Thermal governor for games: keeps the machine from sitting at 85-90 C by trading CPU clock.

The CPU and GPU share heat pipes, so a sustained-hot machine is cooled best by lowering the CPU's
top clock (which also frees power for the GPU). The governor watches the hottest smoothed
temperature and steps the CPU cap down when it stays above the limit, then lets the cap climb back
(to the profile's own cap, or to uncapped) once things have cooled for a while.

Fans are handled elsewhere (they are already at full speed by the time this acts); the governor only
moves the cap, slowly, so a game never sees clocks jumping around.
"""
from argus import cpu_info


class CpuCapGovernor:
    STEP_DOWN_MHZ = 300
    STEP_UP_MHZ = 100
    UNCAPPED_START_MHZ = 4200      # first cap from "no cap" while nothing is known about this CPU's clock
    FIRST_CAP_SHARE = 0.9          # ...otherwise this share of the top clock seen (or the base clock)
    SUSTAIN_S = 15                 # hot this long before the cap is lowered
    MIN_INTERVAL_S = 20            # at least this long between any two changes
    RECOVER_MARGIN_C = 10          # cool = this far under the limit...
    RECOVER_S = 90                 # ...for this long before the cap is raised

    def __init__(self, limit_c=87.0, floor_mhz=2600, ceiling_mhz=0):
        self.limit_c = float(limit_c)
        self.floor = int(floor_mhz)
        self.ceiling = int(ceiling_mhz)        # the profile's own cap; 0 = uncapped
        self.cap = self.ceiling                # cap currently in force (0 = none)
        self._hot_since = self._cool_since = None
        self._last_change = -1e9
        self._clear_clock()

    def _clear_clock(self):
        self.peak_mhz = self.base_mhz = 0
        self._top = self.UNCAPPED_START_MHZ      # an uncapped game is fully recovered above this

    def note_clock(self, mhz, base_mhz=None):
        """Feed the running CPU clock, so a first cap really is below what this CPU does."""
        if base_mhz and 800 <= base_mhz <= 7000:
            self.base_mhz = int(base_mhz)
        if mhz and 800 <= mhz <= 7000:
            self.peak_mhz = max(self.peak_mhz, int(mhz))

    def _first_cap(self):
        seen = self.peak_mhz or self.base_mhz
        if not seen:
            self._top = self.UNCAPPED_START_MHZ
            return self.UNCAPPED_START_MHZ
        self._top = int(seen * self.FIRST_CAP_SHARE) // 100 * 100      # climbing past it again lets go
        return self._top

    def reset(self, limit_c=None, floor_mhz=None, ceiling_mhz=None):
        if limit_c is not None:
            self.limit_c = float(limit_c)
        if floor_mhz is not None:
            self.floor = int(floor_mhz)
        if ceiling_mhz is not None:
            self.ceiling = int(ceiling_mhz)
        self.cap = self.ceiling
        self._hot_since = self._cool_since = None
        self._last_change = -1e9
        self._clear_clock()

    @property
    def lowered(self):
        """True while the governor holds the cap below what the profile asked for."""
        if self.ceiling == 0:
            return self.cap != 0
        return self.cap != 0 and self.cap < self.ceiling

    def at_floor(self):
        return self.cap != 0 and self.cap <= self.floor

    def update(self, temp, now):
        """Feed the hottest smoothed temperature. Returns the new cap in MHz (0 = remove the cap)
        when it changed, else None."""
        if temp is None:
            return None
        if temp >= self.limit_c:
            self._cool_since = None
            if self._hot_since is None:
                self._hot_since = now
            if now - self._hot_since >= self.SUSTAIN_S and now - self._last_change >= self.MIN_INTERVAL_S:
                new = self._first_cap() if self.cap == 0 else max(self.floor, self.cap - self.STEP_DOWN_MHZ)
                if new < self.floor:
                    new = self.floor
                if new != self.cap:
                    self.cap, self._last_change = new, now
                    return new
            return None
        self._hot_since = None
        if temp <= self.limit_c - self.RECOVER_MARGIN_C and self.lowered:
            if self._cool_since is None:
                self._cool_since = now
            if now - self._cool_since >= self.RECOVER_S and now - self._last_change >= self.MIN_INTERVAL_S:
                new = self.cap + self.STEP_UP_MHZ
                if self.ceiling == 0:
                    if new > self._top:
                        new = 0                                  # fully recovered: back to uncapped
                elif new >= self.ceiling:
                    new = self.ceiling
                self.cap, self._last_change = new, now
                self._cool_since = now                           # each step needs a fresh cool period
                return new
        else:
            self._cool_since = None
        return None


class HeatGuard(CpuCapGovernor):
    """The same mechanism for heavy work OUTSIDE games (an installer, a big unzip, a compile).

    Nothing else protects the CPU then: it sat at 100 C for minutes during a game installer. This waits
    longer before acting (a short burst is fine), starts below the everyday clock (with turbo off the CPU
    runs at its base clock, so a cap above that would do nothing) and takes bigger steps. It lets go completely
    once things have cooled. A starting game takes over the cap with its own settings.
    """
    UNCAPPED_START_MHZ = 3600      # replaced by a clock just under this CPU's base clock when that is known
    STEP_DOWN_MHZ = 400
    STEP_UP_MHZ = 200
    SUSTAIN_S = 30
    MIN_INTERVAL_S = 20
    RECOVER_MARGIN_C = 10
    RECOVER_S = 90

    def __init__(self, limit_c=92.0, floor_mhz=2600, ceiling_mhz=0, base_mhz=0):
        if base_mhz:
            self.UNCAPPED_START_MHZ = cpu_info.below_base_mhz(base_mhz)
        super().__init__(limit_c, floor_mhz, ceiling_mhz)
