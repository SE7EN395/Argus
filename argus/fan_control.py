"""Fan decisions and BIOS fan writes."""
import logging
import math
import time

from argus.control_constants import (CRITICAL, FAN_WRITE_FAILS_RELEASE, KEEPALIVE_S, LEAD_C_PER_W, LEAD_FAST_S,
    LEAD_SLOW_S, MIN_FAN_LEVEL, MODE_BIOS, MODE_MANUAL, MODE_TARGET,
    RESUME_ALERT_QUIET_S, REWRITE_S, SENSOR_STALE_S)
from argus.hp_bios import LEVEL_MAX

log = logging.getLogger("argus")


def curve_level(curve, temp):
    """curve: list of (temp_c, rpm) sorted by temp. Returns level (x100 RPM)."""
    pts = sorted(curve)
    # Enforce a non-decreasing curve so higher temps never mean slower fans.
    mono, top = [], 0
    for t, rpm in pts:
        top = max(top, rpm)
        mono.append((t, top))
    if temp <= mono[0][0]:
        rpm = mono[0][1]
    elif temp >= mono[-1][0]:
        rpm = mono[-1][1]
    else:
        rpm = mono[-1][1]
        for (t0, r0), (t1, r1) in zip(mono, mono[1:]):
            if t0 <= temp <= t1:
                rpm = r0 + (r1 - r0) * (temp - t0) / (t1 - t0)
                break
    return max(0, min(LEVEL_MAX, round(rpm / 100)))


class PowerLead:
    """Turns a sudden rise in CPU power into a temporary "extra degrees" for the fan curve.

    A short burst (a click, a page load) barely lifts the fast average above the slow one, so
    it adds little; a real load jump adds up to `cap` degrees for a few seconds, until the slow
    average catches up and the real temperature has taken over. Never subtracts."""

    def __init__(self, c_per_w=LEAD_C_PER_W):
        self.c_per_w = c_per_w
        self.fast = self.slow = None

    def reset(self):
        self.fast = self.slow = None

    def update(self, ppt, dt, cap):
        if ppt is None or cap <= 0:
            self.reset()
            return 0.0
        if self.fast is None:
            self.fast = self.slow = float(ppt)
            return 0.0
        self.fast += (1 - math.exp(-dt / LEAD_FAST_S)) * (ppt - self.fast)
        self.slow += (1 - math.exp(-dt / LEAD_SLOW_S)) * (ppt - self.slow)
        return min(float(cap), self.c_per_w * max(0.0, self.fast - self.slow))


class FanControl:
    """What fan level to run, writing it, and noticing when the BIOS stops obeying."""

    def _release_fans(self, tries=3, pause=0.2):
        """Hand the fans back to the BIOS, retrying a couple of times. True when it worked."""
        for i in range(tries):
            try:
                self.bios.release_to_bios()
                return True
            except Exception:
                log.exception("release_to_bios failed (try %d of %d)", i + 1, tries)
                if i + 1 < tries:
                    time.sleep(pause)
        return False

    def _guard_max_fan(self, maxfan):
        """OMEN Gaming Hub re-enables 'Max fan' at boot, which overrides our fan control.
        Turn it off unless the user switched it on here or we're in HP Default mode."""
        if maxfan and not self._we_set_max and (self.mode != MODE_BIOS or self._boosting):
            try:
                self.bios.set_max_fan(False)
                log.info("turned off max fan set outside this app")
                self._last_written = None
                self._obey_after = time.monotonic() + self.MAXFAN_SETTLE_S
                return False
            except Exception:
                log.exception("max fan guard failed")
        return maxfan

    # ---- fan decision -------------------------------------------------------
    def _decide(self, source):
        """Returns (lvl1, lvl2), or None to leave the fans to the BIOS. Levels Argus computes are
        never below MIN_FAN_LEVEL (a curve point of 0 RPM must not switch a fan off)."""
        if not self._may_write():
            return None
        res = self._decide_raw(source)
        if res is None:
            return None
        return tuple(max(MIN_FAN_LEVEL, lvl) for lvl in res)

    def _decide_raw(self, source):
        hottest = self._ctrl_temp      # smoothed max(CPU, GPU)

        if self._bench:
            return (LEVEL_MAX, LEVEL_MAX)        # GPU curve test: steady, full cooling
        strat = self._game_fan_strategy() if self._boosting else None
        if strat == "max":
            if not self._saving():
                return (LEVEL_MAX, LEVEL_MAX)
            strat = None                         # battery saving: no max fans, follow the app's mode

        if self.mode == MODE_BIOS and not self._boosting:
            self._critical = False
            return None
        if time.monotonic() - self._last_valid_cpu_t > SENSOR_STALE_S:
            # Can't see temperatures: fail safe to the firmware's own control.
            return None

        crit_on, crit_off = CRITICAL.get(source, CRITICAL["ACPI"])
        if hottest is not None:
            if hottest >= crit_on:
                self._critical = True
            elif hottest <= crit_off:
                self._critical = False
        if self._critical:
            self._hold.set(LEVEL_MAX)          # target mode resumes from full speed, easing down
            return (LEVEL_MAX, LEVEL_MAX)

        if self.mode == MODE_MANUAL and not self._boosting:
            return tuple(max(0, min(LEVEL_MAX, round(r / 100))) for r in self.manual)

        if strat == "target" or (strat is None and self.mode == MODE_TARGET):
            target = float(self._profile["target_c"]) if strat == "target" else self.target_c
            lvl = self._target_level(hottest, target)
            return None if lvl is None else (lvl, lvl)

        # Auto curve (also used while gaming with "Auto curve" fans)
        if self.fans_linked:
            if hottest is None:
                return (self._auto_level, self._auto_level) if self._auto_level else None
            self._auto_level = self._follow(self._auto_level, self.curve, hottest + self._lead)
            return (self._auto_level, self._auto_level)
        # Separate curves: CPU fan <- CPU temp; GPU fan <- GPU temp (CPU temp while the
        # NVIDIA GPU sleeps - both fans share the heat pipes).
        t1 = self._ema_cpu if self._ema_cpu is not None else hottest
        t2 = self._ema_gpu if self._ema_gpu is not None else t1
        if t1 is None:
            return (self._auto_level, self._auto_level2) if self._auto_level else None
        self._auto_level = self._follow(self._auto_level, self.curve, t1 + self._lead)   # CPU power: CPU fan
        self._auto_level2 = self._follow(self._auto_level2, self.curve_gpu, t2)
        return (self._auto_level, self._auto_level2)

    def _target_level(self, hottest, target):
        """Hold the smoothed temperature (plus the power head start) at `target` C."""
        now = time.monotonic()
        dt = 0.5 if self._hold_t is None else max(0.1, min(2.0, now - self._hold_t))
        self._hold_t = now
        if hottest is None:
            return int(round(self._hold.level)) if self._hold.level is not None else None
        temp = hottest + self._lead
        return self._hold.update(temp, target, dt,
                                 start_level=curve_level(self.curve, temp),
                                 backstop_level=curve_level(self.curve, temp))

    def _follow(self, level, curve, temp):
        """Speed up immediately; slow down only after temps drop `hyst` C, by at most
        `step_down` levels (x100 RPM) per tick."""
        want = curve_level(curve, temp)
        if want >= level:
            return want
        down = curve_level(curve, temp + self.hyst)
        if down < level:
            return max(down, level - max(1, self.step_down))
        return level

    MAXFAN_SETTLE_S = 25    # fans need this long to spin down from full speed after max-fan is released

    def _check_bios_obeys(self, fans, maxfan):
        """The BIOS sometimes silently ignores SetFanLevel (seen after OMEN Hub was removed /
        max-fan toggles). Re-sending the HP thermal mode re-enables it."""
        tgt = self._last_written
        if tgt is None or maxfan or None in fans:
            return
        now = time.monotonic()
        prev, self._obey_prev = self._obey_prev, (fans, now)
        if prev and now - prev[1] < 10:
            # Fans that are visibly moving toward the target are just spinning up/down (a full
            # change takes 10+ s); a real dropout leaves them stuck. Seen in real games: both
            # "wanted 5500, got 3700" and "wanted 1800, got 2600" were ramps, not dropouts.
            for i in (0, 1):
                d_prev, d_new = prev[0][i] - tgt[i], fans[i] - tgt[i]
                closer = abs(d_new) <= abs(d_prev) - 2                      # clearly nearer than before
                overshoot = d_new * d_prev < 0 and abs(d_new) > self.OBEY_TOLERANCE   # ran past the target
                if closer and not overshoot:
                    return
        if now - self._last_write_t < self.OBEY_GRACE_S or now < self._obey_after:
            return
        off1, off2 = abs(fans[0] - tgt[0]), abs(fans[1] - tgt[1])
        if off1 <= self.OBEY_TOLERANCE or off2 <= self.OBEY_TOLERANCE:
            return
        if now - self._last_unlock_t < self.UNLOCK_COOLDOWN_S:
            return
        self._last_unlock_t = now
        if now - self._last_resume_t < RESUME_ALERT_QUIET_S:
            # Expected right after sleep (the EC forgot manual control): repair it, but do not alarm the user.
            log.info("BIOS dropout right after resume (target %s, actual %s): re-sending HP mode", tgt, fans)
            self.recorder.event('dropout', 'BIOS dropout right after resume (expected); restored')
        else:
            log.warning("BIOS ignoring fan speed (target %s, actual %s): re-sending HP mode", tgt, fans)
            self.recorder.event('dropout', f'BIOS ignored fan speed (wanted {tgt[0]*100} RPM, got {fans[0]*100}); restored')
            self._raise_alerts(self.alerter.external(
                'fan_dropout', 'The HP BIOS stopped following the fan speed; the app restored it.'))
        try:
            self.bios.set_hp_mode(self._perf_on)
            self.bios.set_fan_levels(*tgt)
            self._last_write_t = now
        except Exception:
            log.exception("fan control unlock failed")

    def _apply(self, target):
        now = time.monotonic()
        if target is None:
            if not self._released:
                try:
                    self.bios.release_to_bios()
                    self._released = True
                    self._last_written = None
                except Exception:
                    log.exception("release_to_bios failed")  # retried next tick
            return
        self._released = False
        if now - self._last_keepalive > KEEPALIVE_S:
            # The EC drops manual fan control ~130 s after the last HP-mode command, and
            # SetFanLevel alone doesn't renew it. Re-send the (unchanged) mode, then the speed.
            self._last_keepalive = now
            try:
                self.bios.set_hp_mode(self._perf_on)
                self._last_written = None
            except Exception:
                log.exception("fan control keep-alive failed")
        if target != self._last_written or now - self._last_write_t > REWRITE_S:
            try:
                self.bios.set_fan_levels(*target)
                self._last_written = target
                self._last_write_t = now
                self._write_fails = 0
            except Exception:
                log.exception("set_fan_levels failed")
                self._write_fails += 1
                if self._write_fails >= FAN_WRITE_FAILS_RELEASE:
                    # The fans would stay at whatever level was written last while the loop looks
                    # healthy (so the watchdog stays quiet): give them back to the BIOS instead.
                    self._write_fails = 0
                    log.error("fan speed could not be set %d times in a row: handing fans to the BIOS",
                              FAN_WRITE_FAILS_RELEASE)
                    try:
                        self.bios.release_to_bios()
                        self._last_written = None
                    except Exception:
                        log.exception("release_to_bios failed")
