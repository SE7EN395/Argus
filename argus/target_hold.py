"""Temperature-target fan control: hold the (smoothed) temperature at a value the user picks.

The fan level is an integrator: while the temperature is above the target the level climbs,
the further above the faster; while it is below, the level sinks slowly. Inside a small dead
band nothing changes, so the fans don't hunt. Rate limits keep it smooth: it can speed up
quickly (heat is the danger) but slows down gently (no surging).
"""
from argus.hp_bios import LEVEL_MAX

DEADBAND_C = 1.0      # +/- degrees around the target where the level holds still
KP_UP = 0.8           # levels per second, per degree above the dead band
KICK_UP = 0.3         # extra levels per second as soon as it is above the dead band
MAX_UP = 4.0          # levels per second (400 RPM/s)
KP_DOWN = 0.12        # levels per second, per degree below the dead band
MAX_DOWN = 0.6        # levels per second (60 RPM/s)
FLOOR = 20            # never below 2000 RPM (the default curve's lowest speed)
BACKSTOP_C = 8.0      # this far over the target the user's own curve becomes a minimum


class TargetHold:
    def __init__(self):
        self.level = None          # current fan level (x100 RPM); None until started

    def reset(self):
        self.level = None

    def set(self, level):
        """Force the level (e.g. to full speed while the safety latch is on) so the decay starts there."""
        self.level = float(max(FLOOR, min(LEVEL_MAX, level)))

    def update(self, temp, target, dt, start_level, backstop_level=0):
        """Returns the fan level (int, x100 RPM) for this tick.

        start_level   level to begin from when not running yet (e.g. what the curve gives now)
        backstop_level  minimum level used when the temperature is far above the target
        """
        if self.level is None:
            self.set(start_level)
        err = temp - target
        if err > DEADBAND_C:
            rate = min(MAX_UP, KICK_UP + KP_UP * (err - DEADBAND_C))
        elif err < -DEADBAND_C:
            rate = -min(MAX_DOWN, KP_DOWN * (-err - DEADBAND_C))
        else:
            rate = 0.0
        self.level = max(FLOOR, min(LEVEL_MAX, self.level + rate * dt))
        if err >= BACKSTOP_C:
            self.level = max(self.level, min(LEVEL_MAX, backstop_level))
        return int(round(self.level))
