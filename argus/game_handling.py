"""What happens while a game runs."""
import logging
import os
import subprocess
import threading
import time

from argus import game_profiles
from argus import system_tools
from argus import why_hot
from argus.control_constants import (AFTERBURNER_EXE, GAME_END_GRACE_S, GAME_FAN_MAX, NO_WINDOW, WHY_HOT_EVERY_S,
    WHY_HOT_MIN_SHARE, WHY_HOT_TOP_N)
from argus.fps import foreground_process_name

log = logging.getLogger("argus")


class GameHandling:
    """Game detection to boost, per-game profiles, Auto-protect, heat guard and GPU curve."""

    # ---- game boost ---------------------------------------------------------
    def _update_game(self):
        found = self._safe(self.games.find)
        now = time.monotonic()
        if found:
            self._game = found
            self._game_seen_t = now
        elif self._game and now - self._game_seen_t > GAME_END_GRACE_S:
            log.info("game ended: %s", self._game)
            self._game = None

        if self._game and not self.recorder.active:
            pkey, pprof = self._resolve_profile()
            self.recorder.start((pprof or {}).get("name") or self._game,
                                {'game_boost': self.game_boost, 'battery': bool(self._on_batt), 'profile': pkey})
        elif not self._game and self.recorder.active:
            path = self.recorder.finish()
            if path:
                self._session_seq += 1
                self._session_done = (self._session_seq, path)
        if self.nvsvc:
            # Any detected game gets NVIDIA's services (Dynamic Boost), even with Game Boost off.
            self.nvsvc.set_needed(bool(self._game) or self._bench)
        if not self._game:
            self._boost_suppressed = None
        want = bool(self.game_boost and self._game and self._game != self._boost_suppressed)
        if want and not self._boosting:
            log.info("game detected: %s -> boost", self._game)
            self.recorder.event('boost', 'Game Boost on')
            if self.nvsvc:
                self.nvsvc.set_needed(True)   # NVIDIA power manager (Dynamic Boost) first
            self._boosting = True
            self._last_written = None
            self._hold.reset()
            self._profile_key, self._profile = self._resolve_profile()
            if self._profile:
                log.info("game profile: %s (%s)", self._profile["name"] or self._profile_key, self._profile_key)
                self.recorder.event('profile', f"Profile: {self._profile['name'] or self._profile_key}")
            eff = self._effective()
            if eff["perf"] and not self._saving():
                self._set_perf(True)
            if eff["ab"]:
                self._afterburner(True)
            self._cpu_cap(True)
        elif not want and self._boosting:
            self._end_boost()
        elif self._boosting:
            key, prof = self._resolve_profile()        # e.g. the real game process appeared after its launcher
            if key != self._profile_key:
                self._switch_profile(key, prof)

    def _govern(self, now):
        """Thermal governor: if the hottest of CPU/GPU stays above the limit, lower the CPU cap a
        step; raise it again once things have cooled for a while."""
        if not self._boosting or self._bench:
            self._guard_step(now)
            return
        eff = self._effective()
        if not eff["governor"]:
            return
        temps = [t for t in (self._ema_cpu, self._ema_gpu) if t is not None]
        if not temps:
            return
        hot = max(temps)
        new = self._gov.update(hot, now)
        if new is None:
            return
        old = self._cap_old()
        if new > 0:
            self._req_cap(new, "by the thermal governor")
        else:
            self._req_cap(0)
        msg = f"CPU cap {old or 'none'} -> {new or 'none'} MHz ({hot:.0f} C, limit {self._gov.limit_c:.0f} C)"
        log.info("governor: %s", msg)
        self.recorder.event('governor', msg)
        if new and self._gov.at_floor() and old and new < old:
            self._raise_alerts(self.alerter.external(
                'cpu_limit', f"Still hot at the lowest CPU cap ({new} MHz). "
                             "Consider a cooling pad or lower graphics settings."))

    def _fps_follow(self):
        """Measure FPS only while a game runs, and only for its processes."""
        names = set()
        if self._game:
            names = set(self.games.last_names or ())
            if not names:                       # found only as "a full-screen app": use the window in front
                fg = self._safe(foreground_process_name)
                if fg:
                    names = {fg}
        self._safe(lambda: self.fps.follow(names))

    def _guard_step(self, now):
        """Heat guard: outside games, lower the CPU's top clock when it stays too hot."""
        if self._boosting or self._bench or not self.guard_enabled or not self._may_write():
            return                          # monitor-only: no cap can be set, so none may be announced
        new = self._guard.update(self._ema_cpu, now)
        if new is None:
            return
        old = self._cap_old()
        if new > 0:
            self._req_cap(new, "by the heat guard")
        else:
            self._req_cap(0)
        log.info("heat guard: CPU cap %s -> %s MHz (CPU %.0f C, limit %.0f C)", old or "none", new or "none",
                 self._ema_cpu or -1, self._guard.limit_c)
        if new and not old:
            self._raise_alerts(self.alerter.external(
                "heat_guard", f"The CPU stayed above {self._guard.limit_c:.0f} °C with no game running, so its "
                              f"top speed is limited to {new / 1000:.1f} GHz until it cools down."))
            self._why_hot_start(now)

    # ---- "why is it hot?" ------------------------------------------------------
    def _why_hot_start(self, now):
        """The heat guard just capped the CPU: find out (off the tick) which programs are using it. At most
        once per WHY_HOT_EVERY_S, one thread at a time. Never runs the real process scan in dry-run."""
        sampler = self._why_sampler
        if sampler is None:
            if self._dry():
                return
            sampler = why_hot.sample_cpu_times
        if now - self._why_last_t < WHY_HOT_EVERY_S or (self._why_thread and self._why_thread.is_alive()):
            return
        self._why_last_t = now
        t = threading.Thread(target=self._why_hot_run, args=(sampler,), name="argus-why-hot", daemon=True)
        self._why_thread = t
        t.start()

    def _why_hot_run(self, sampler):
        try:
            top = why_hot.measure(sampler, ncpu=os.cpu_count() or 1, min_share=WHY_HOT_MIN_SHARE, n=WHY_HOT_TOP_N,
                                  **self._why_kw)
            if top:
                log.info("heat guard: CPU busy with: %s", why_hot.format_log(top))
                with self._lock:
                    self._why_result = top
        except Exception:
            log.exception("why-is-it-hot sampling failed")

    def _why_hot_poll(self):
        """Tick: raise the one extra alert when the sampler thread has a result (a None check; the lock
        only when there is something to take)."""
        if self._why_result is None:
            return
        with self._lock:
            top, self._why_result = self._why_result, None
        if top:
            self._raise_alerts(self.alerter.external("heat_guard_why", why_hot.format_report(top)))

    # ---- game profiles ----------------------------------------------------
    def _effective(self):
        """The settings that apply to the game running right now: its profile, else the global ones."""
        if self._profile:
            return self._profile
        return {"fan": "max" if self.game_fan == GAME_FAN_MAX else "mode", "target_c": self.target_c,
                "perf": self.game_perf, "cpu_cap_mhz": self.game_cpu_cap, "cpu_max_pct": self.game_cpu_max_pct,
                "ab": self.game_ab,
                "ab_profile": self.ab_profile, "governor": self.gov_enabled, "limit_c": self.gov_limit,
                "floor_mhz": self.gov_floor}

    def _resolve_profile(self):
        names = set(self.games.last_names or ())
        if self._game:
            names.add(self._game.lower())
        return game_profiles.resolve(self.profiles, names)

    def _switch_profile(self, key, prof):
        """The matching profile changed while a game is running: re-apply only what differs."""
        if key == self._profile_key and prof == self._profile:
            return
        old = self._effective()
        self._profile_key, self._profile = key, prof
        label = (prof or {}).get("name") or key or "global settings"
        log.info("game profile -> %s", label)
        self.recorder.event('profile', f"Profile: {label}")
        self._last_written = None
        self._hold.reset()
        eff = self._effective()
        want_perf = bool(eff["perf"] and not self._saving())
        if want_perf != self._perf_want or self._perf_pending:
            self._set_perf(want_perf)
        if eff["ab"] != old["ab"] or (eff["ab"] and eff["ab_profile"] != old["ab_profile"]):
            if eff["ab"]:
                self._afterburner(True)
            elif self._ab_launched:
                self._afterburner(False)
        self._reapply_cpu(old)

    def _gov_params(self, eff):
        cap = int(eff["cpu_cap_mhz"])
        floor = min(int(eff["floor_mhz"]), cap) if cap else int(eff["floor_mhz"])
        return eff["limit_c"], floor, cap

    def _reapply_cpu(self, old):
        """Settings changed mid-game: touch the power plan only for what really changed (no
        clear-then-reapply flicker), and retune the governor in place when only its inputs moved."""
        eff = self._effective()
        if int(eff.get("cpu_max_pct", 0)) != int(old.get("cpu_max_pct", 0)):
            self._req_max_state(True)
        limit, floor, cap = self._gov_params(eff)
        cap_changed = int(old["cpu_cap_mhz"]) != cap
        gov_changed = (old["governor"], old["limit_c"], old["floor_mhz"]) !=             (eff["governor"], eff["limit_c"], eff["floor_mhz"])
        if cap_changed:
            self._gov.reset(limit, floor, cap)
            if cap > 0:
                self._req_cap(cap, "for gaming")
            else:
                self._req_cap(0)
        elif gov_changed:
            self._gov.limit_c, self._gov.floor = float(limit), int(floor)    # same cap, state kept
            if not eff["governor"] and self._gov.lowered:
                self._gov.reset()                                           # governor off: back to the profile's cap
                if cap > 0:
                    self._req_cap(cap, "for gaming")
                else:
                    self._req_cap(0)

    def _game_fan_strategy(self):
        """How fans run while a game boosts: 'max', 'target', 'curve', or None = follow the app's mode."""
        if self._profile:
            return {"max": "max", "target": "target", "auto": "curve"}[self._profile["fan"]]
        return "max" if self.game_fan == GAME_FAN_MAX else None

    def _end_boost(self):
        if self._boosting:
            log.info("boost off")
        self._boosting = False
        self._last_written = None
        self._released = False
        if self._perf_on or self._perf_pending:
            self._set_perf(False)
        self._afterburner(False)
        self._cpu_cap(False)
        self._profile, self._profile_key = None, None

    @staticmethod
    def _afterburner_running():
        r = system_tools.run_system_tool("tasklist.exe", ["/FI", "IMAGENAME eq MSIAfterburner.exe", "/NH"])
        return r is not None and "MSIAfterburner.exe" in (r.stdout or "")

    def _afterburner(self, start):
        """Start Afterburner with the game profile (curve), or close it if we started it.
        The curve stays applied in the driver after Afterburner exits; closing it lets the
        NVIDIA GPU power down again when idle."""
        if start and not self._may_write():
            return
        try:
            if self._dry():
                return                      # tests must never start or stop real programs
            if start:
                if not os.path.exists(AFTERBURNER_EXE):
                    return
                slot = int(self._effective()["ab_profile"])
                if self._afterburner_running():
                    # Already open (user started it): just apply the profile, don't own it.
                    subprocess.Popen([AFTERBURNER_EXE, f"-Profile{slot}"], creationflags=NO_WINDOW)
                    log.info("Afterburner already running; applied Profile%d", slot)
                    return
                subprocess.Popen([AFTERBURNER_EXE, f"-Profile{slot}"], creationflags=NO_WINDOW)
                self._ab_launched = True
                log.info("Afterburner started with Profile%d", slot)
            elif self._ab_launched:
                r = system_tools.run_system_tool("taskkill.exe", ["/IM", "MSIAfterburner.exe", "/F"])
                if r is None:
                    log.error("Afterburner could not be closed")
                    return
                self._ab_launched = False
                log.info("Afterburner closed")
        except Exception:
            log.exception("afterburner control failed")

    def _set_perf(self, on):
        """Performance mode on/off. The wanted state is remembered: a failed switch is retried (every
        few seconds, from the loop) instead of being forgotten. A failed switch-OFF still clears
        _perf_on at once, so the keep-alive can never re-assert Performance mode."""
        on = bool(on)
        self._perf_want = on
        try:
            self.bios.set_hp_mode(on)
            self._perf_on = on
            self._perf_pending = False
            log.info("HP mode -> %s", "Performance" if on else "Default")
        except Exception:
            log.exception("set_hp_mode failed (will retry)")
            self._perf_pending = True
            if not on:
                self._perf_on = False
