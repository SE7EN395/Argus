"""CPU power limits held for games and for Cooler idle."""
import logging
import os
import threading

from argus.control_constants import BOOST_LOG_S, BOOST_OVER_BASE, BOOST_SAMPLES, FLUSH_S
from argus.power_plan import PowerPlan

log = logging.getLogger("argus")

# What a restore file may hold. Any program running as the user can edit it, and Argus applies it as admin.
SAVED_PCT_MIN, SAVED_BOOST_MAX = 20, 6
SAVED_MHZ_MIN, SAVED_MHZ_MAX = 100, 10000


class PowerControl(PowerPlan):
    """CPU cap, Max processor state and Cooler idle: what is wanted, applied and restored."""

    def _power_active(self):
        w = self._power_w
        return w is not None and w.is_alive() and threading.current_thread() is not w

    def _power_flush(self, timeout=FLUSH_S):
        """Block until the power-plan worker has done everything asked of it (shutdown only)."""
        if not self._power_active():
            return True
        ok = self._power_w.wait_idle(timeout)
        if not ok:
            log.error("power plan restore still running after %s s: leaving it (the restore file stays)", timeout)
        return ok

    # -- wishes (tick thread) --
    def _req_cap(self, mhz, why=""):
        """Wish for the CPU cap: mhz > 0 caps, 0 removes it. Returns at once when the worker runs."""
        if mhz > 0 and not self._may_write():
            return
        if not self._power_active():
            if mhz > 0:
                self._cap_apply(mhz, why)
            else:
                self._cap_clear()
            return
        with self._off_lock:
            self._want_cap, self._cap_why, self._cap_dirty = int(mhz), why, True
        self._power_w.poke()
        if self._offtick_wait:
            self._power_w.wait_idle(30)

    @staticmethod
    def _clean_idle_pct(v):
        """Cooler idle's value: 50..99 only (100 would allow boost, which is what it exists to stop)."""
        try:
            if isinstance(v, bool):
                raise ValueError
            return max(50, min(99, int(v)))
        except (TypeError, ValueError, OverflowError):
            return 99

    def _cooler_active(self):
        return bool(self.cooler_idle and not self._cooler_suppressed and not self._stopping)

    def _cooler_holding(self):
        """True while Cooler idle is what holds Max processor state (not a game, not suppressed)."""
        return bool(self._cooler_active() and not self._boosting and self._pct_now == self.idle_max_pct)

    def _pct_wish(self, on):
        """The Max processor state (AC %) this tick wishes for, or None = put the user's own value back:
        while a game boosts (`on`) its own cpu_max_pct (0 = leave it alone = the user's value);
        else idle_max_pct while Cooler idle is on; else the user's value. Tick thread only."""
        if on and not self._stopping:
            try:
                return int(self._effective().get("cpu_max_pct", 0)) or None
            except Exception:
                log.exception("max processor state wish unreadable")
                return None
        if self._cooler_active():
            return self.idle_max_pct
        return None

    def _req_max_state(self, on):
        """Wish for Max processor state (see _pct_wish); `on` = a game is boosting. While Cooler idle is
        what holds it, processor boost mode is also wished off: a second switch for when the limit alone
        does not stop boost. A game gets the user's own boost mode."""
        want = self._pct_wish(on) if self._may_write() else None
        boost_off = want is not None and self._cooler_active() and not (on and not self._stopping)
        if not self._power_active():
            self._max_state(want is not None, want, boost_off)
            return
        with self._off_lock:
            self._want_pct, self._want_boost_off, self._pct_dirty = want, boost_off, True
        self._power_w.poke()
        if self._offtick_wait:
            self._power_w.wait_idle(30)

    def _cap_old(self):
        """The cap before a governor step, for its log line and alert: the last WISH when a worker
        applies it (it is the governor's own value), else what is in force."""
        if self._power_active():
            with self._off_lock:
                return self._want_cap
        return self._cap_now

    # -- workers --
    def _power_pass(self):
        """Bring the power plan to the newest wish (worker thread). The existing apply/restore functions
        do the work and keep the backup-file bookkeeping; the wish is read again for each part, so a value
        that was superseded while an earlier part ran is never applied."""
        with self._off_lock:
            retry, self._retry_req = self._retry_req, False
            plan_check, self._plan_check_req = self._plan_check_req, False
            reactivate, self._reactivate_req = self._reactivate_req, False
            pct_dirty, want_pct, self._pct_dirty = self._pct_dirty, self._want_pct, False
            boost_off = self._want_boost_off
        try:
            if pct_dirty:
                self._max_state(want_pct is not None, want_pct, boost_off)
            elif retry and self._pct_restore_pending and want_pct is None:
                self._max_state(False)
            elif plan_check and want_pct is not None and self._plan_changed():
                self._max_state(True, want_pct, boost_off)  # the plan was switched or deleted under Cooler idle
        except Exception:
            log.exception("max processor state pass failed")
        if reactivate:
            try:
                self._reactivate_plan()
            except Exception:
                log.exception("power plan re-activation failed")
        with self._off_lock:
            cap_dirty, want_cap, why, self._cap_dirty = self._cap_dirty, self._want_cap, self._cap_why, False
        try:
            if cap_dirty:
                if want_cap > 0:
                    self._cap_apply(want_cap, why)
                else:
                    self._cap_clear()
            elif retry and self._cap_clear_pending and want_cap == 0:
                self._cap_clear()
        except Exception:
            log.exception("cpu cap pass failed")

    def _boost_watch(self, s, now):
        """Cooler idle exists to stop boost. If the clock is above base while it holds, say so (with what
        the power plan really holds) and activate the plan again."""
        mhz, base = s.get("cpu_mhz"), s.get("cpu_base_mhz")
        if not (mhz and base and self._on_batt is False and self._cooler_holding()):
            self._boost_seen = 0
            return
        if (mhz, s.get("cpu_mhz_t")) == self._boost_sample:
            return                                  # the same reading as last tick
        self._boost_sample = (mhz, s.get("cpu_mhz_t"))
        self._boost_seen = self._boost_seen + 1 if mhz > base * BOOST_OVER_BASE else 0
        if self._boost_seen < BOOST_SAMPLES or now - self._boost_t < BOOST_LOG_S:
            return
        self._boost_t, self._boost_seen = now, 0
        log.warning("boost while Cooler idle holds: clock %d MHz, base %d MHz", mhz, base)
        if self._power_active():
            with self._off_lock:
                self._reactivate_req = True
            self._power_w.poke()
        else:
            self._reactivate_plan()

    def _reactivate_plan(self):
        """Log what the active plan holds, then activate it again (its values are not changed)."""
        scheme = self._active_scheme()
        log.warning("active plan %s holds Max processor state %s%% and boost mode %s on AC: activating it again",
                    scheme or "?", self._procthrottlemax_ac(scheme), self._procboost_ac(scheme))
        if not self._write_scheme(None, ()):
            log.error("the power plan could not be activated again")

    def _plan_changed(self):
        """True when the power plan in use is no longer the one the saved Max processor state belongs to, or that
        plan was deleted. Then writing to the saved plan would miss the plan that matters, so the old plan gets
        its own value back and the work starts over on the active one. False when no plan was recorded (an
        old-format backup) or the plan cannot be read."""
        scheme = self._pct_scheme
        if not scheme:
            return False
        if not self._scheme_exists(scheme):
            return True
        active = self._active_scheme()
        return bool(active) and active != scheme

    def _max_state(self, on, want=None, boost_off=False):
        """Set (on) or restore (off) Maximum processor state for a game. Saves your own value first
        and keeps a restore file, so a crash mid-game cannot leave the game value behind.
        `want` = the percentage, given by the worker (it must not read the tick's settings); else the
        effective settings are read. `boost_off` = also hold processor boost mode at 0 (Cooler idle);
        without it, a boost mode we changed goes back to the saved value."""
        try:
            if on:
                want = int(self._effective().get("cpu_max_pct", 0)) if want is None else int(want)
                if want <= 0:
                    self._max_state(False)
                    return
                self._pct_restore_pending = False
                if self._pct_saved is not None and self._plan_changed():
                    log.info("power plan changed or removed while Max processor state was held: restoring the old plan")
                    if not self._restore_pct():
                        self._pct_restore_pending = True
                        log.error("Max processor state of the old plan could not be restored: will retry")
                        return
                if self._pct_saved is None and not self._load_pct_backup():
                    scheme = self._active_scheme()
                    cur = None if self._plan_unreadable(scheme) else self._procthrottlemax_ac(scheme)
                    if cur is None:
                        return                       # unreadable: leave it alone
                    if cur == want and not (boost_off and self._procboost_ac(scheme)):
                        self._pct_now = want         # already what is wanted: nothing to change or restore
                        return
                    self._pct_saved, self._pct_scheme = cur, scheme
                    self._write_pct_backup(cur, scheme)
                    log.info("Max processor state %d%% (was %d%%)", want, cur)
                if boost_off and self._boost_saved is None:
                    mode = self._procboost_ac(self._pct_scheme)
                    if mode:                         # readable and not already off: save it before changing it
                        self._boost_saved = mode
                        self._write_pct_backup(self._pct_saved, self._pct_scheme)
                        log.info("processor boost mode off for Cooler idle (was %d)", mode)
                ok = self._set_procthrottlemax_ac(want, self._pct_scheme)
                if ok and self._boost_saved is not None:
                    ok = self._set_procboost_ac(0 if boost_off else self._boost_saved, self._pct_scheme)
                if ok:
                    self._pct_now = want
                else:
                    log.error("Max processor state could not be set")
            elif self._pct_saved is not None:
                if self._restore_pct():
                    log.info("Max processor state restored")
                else:
                    self._pct_restore_pending = True
                    log.error("Max processor state could not be restored: will retry")
            else:
                self._pct_now = None
                self._pct_restore_pending = False
        except Exception:
            log.exception("max processor state change failed")

    def _restore_pct(self):
        """Write the saved Max processor state back to its own scheme and verify it. The backup
        file goes only after a verified restore."""
        pct, scheme = self._pct_saved, self._pct_scheme
        if scheme and not self._scheme_exists(scheme):
            # The plan we changed was deleted, and the game value went with it: nothing to put back.
            log.warning("power scheme %s no longer exists: dropping the Max processor state backup", scheme)
            self._pct_now = None
            self._pct_saved = self._pct_scheme = self._boost_saved = None
            self._pct_restore_pending = False
            self._write_pct_backup(None)
            return True
        ok = self._set_procthrottlemax_ac(pct, scheme) and self._procthrottlemax_ac(scheme) == pct
        boost = self._boost_saved
        if ok and boost is not None:
            ok = self._set_procboost_ac(boost, scheme) and self._procboost_ac(scheme) == boost
        if ok:
            self._pct_now = None
            self._pct_saved = self._pct_scheme = self._boost_saved = None
            self._pct_restore_pending = False
            self._write_pct_backup(None)
        return bool(ok)

    def _pct_backup_path(self):
        return os.path.join(os.path.dirname(self._state_path), "max_state_restore.txt") if self._state_path else None

    def _write_pct_backup(self, pct, scheme=None):
        p = self._pct_backup_path()
        if not p:
            return
        try:
            if pct is None:
                if os.path.exists(p):
                    os.remove(p)
            else:
                with open(p, "w", encoding="utf-8") as f:
                    # "pct", "pct,scheme" or "pct,scheme,boost" (scheme may then be empty)
                    text = f"{int(pct)},{scheme}" if scheme else str(int(pct))
                    if self._boost_saved is not None:
                        text = f"{int(pct)},{scheme or ''},{int(self._boost_saved)}"
                    f.write(text)
        except OSError:
            log.exception("max state backup write failed")

    def _load_pct_backup(self):
        """Adopt the value saved by an earlier run as 'the original' (it is the truth: what the power
        plan holds now may still be our game value). True when a usable backup was found."""
        p = self._pct_backup_path()
        if not p or not os.path.exists(p):
            return False
        try:
            with open(p, encoding="utf-8") as f:
                parts = f.read().strip().split(",")
            pct = int(parts[0])
            boost = int(parts[2]) if len(parts) > 2 else None
            if not (SAVED_PCT_MIN <= pct <= 100) or not (boost is None or 0 <= boost <= SAVED_BOOST_MAX):
                raise ValueError(f"out of range: {parts}")
            self._pct_saved, self._boost_saved = pct, boost
            self._pct_scheme = parts[1].strip().lower() if len(parts) > 1 and parts[1].strip() else None
            return True
        except Exception:
            log.exception("max state backup unreadable")
            return False

    def _recover_max_state(self):
        """If the app was killed mid-game, put your own Maximum processor state back."""
        if self._pct_saved is None and not self._load_pct_backup():
            return
        self._pct_restore_pending = False
        if self._restore_pct():
            log.info("recovered Max processor state left by a previous run")
        else:
            self._pct_restore_pending = True      # the backup file stays; the loop keeps retrying
            log.error("max state recovery failed; will retry")

    def _cpu_cap(self, on):
        """Start/stop the CPU clock cap for a game. The cap keeps shader compiles and CPU-heavy
        scenes from pushing the CPU to ~99 C (shared cooling also gives the GPU more power); the
        thermal governor then moves it within [floor, the profile's cap] as temperatures demand."""
        self._req_max_state(on)
        if on:
            eff = self._effective()
            cap = int(eff["cpu_cap_mhz"])
            if self._guard.cap:
                log.info("heat guard: a game started, handing the CPU cap to Game Boost")
                self._guard.reset()
                if cap == 0:
                    self._req_cap(0)                  # this game wants no cap: lift the guard's
            floor = min(int(eff["floor_mhz"]), cap) if cap else int(eff["floor_mhz"])
            self._gov.reset(eff["limit_c"], floor, cap)
            if cap > 0:
                self._req_cap(cap, "for gaming")
        else:
            self._req_cap(0)
            self._gov.reset()
            self._guard.reset()

    def _cap_apply(self, mhz, why=""):
        try:
            self._cap_clear_pending = False
            if self._cpu_cap_saved is None and not self._load_cap_backup():
                # (A backup file that already exists holds the true original: values read now could be
                # a cap left by a crashed run, so they must never replace it.)
                scheme = self._active_scheme()
                vals = None if self._plan_unreadable(scheme) else self._procfreqmax(scheme)
                if vals is None:
                    log.error("power plan unreadable: CPU cap not applied")
                    return
                self._cpu_cap_saved, self._cap_scheme = vals, scheme
                self._write_cap_backup(vals, scheme)
                log.info("CPU capped at %d MHz %s (was %s)", mhz, why, vals)
            if self._set_procfreqmax(mhz, mhz, self._cap_scheme):
                self._cap_now = mhz
            else:
                log.error("CPU cap of %d MHz could not be set", mhz)
        except Exception:
            log.exception("cpu cap failed")

    def _restore_cap(self):
        """Write the saved cap values back to their own scheme and verify; the backup file goes only
        after a verified restore."""
        vals, scheme = tuple(self._cpu_cap_saved), self._cap_scheme
        if scheme and not self._scheme_exists(scheme):
            log.warning("power scheme %s no longer exists: dropping the CPU cap backup", scheme)
            self._cpu_cap_saved = self._cap_scheme = None
            self._write_cap_backup(None)
            return True
        ok =self._set_procfreqmax(vals[0], vals[1], scheme) and (self._dry() or self._procfreqmax(scheme) == vals)
        if ok:
            self._cpu_cap_saved = self._cap_scheme = None
            self._write_cap_backup(None)
        return bool(ok)

    def _cap_clear(self):
        try:
            if self._cpu_cap_saved is not None:
                saved = self._cpu_cap_saved
                if not self._restore_cap():
                    self._cap_clear_pending = True
                    log.error("CPU cap could not be removed: will retry")
                    return
                log.info("CPU cap removed (restored %s)", saved)
            self._cap_clear_pending = False
            self._cap_now = 0
        except Exception:
            log.exception("cpu cap failed")
            if self._cpu_cap_saved is not None:
                self._cap_clear_pending = True       # still capped: the retry loop must try again

    def _cap_backup_path(self):
        return os.path.join(os.path.dirname(self._state_path), "cpu_cap_restore.txt") if self._state_path else None

    def _write_cap_backup(self, vals, scheme=None):
        p = self._cap_backup_path()
        if not p:
            return
        try:
            if vals is None:
                if os.path.exists(p):
                    os.remove(p)
            else:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(f"{vals[0]},{vals[1]},{scheme}" if scheme else f"{vals[0]},{vals[1]}")
        except OSError:
            log.exception("cap backup write failed")

    def _load_cap_backup(self):
        """Adopt the values saved by an earlier run as the original (see _cap_apply). Old files hold
        just 'ac,dc'; newer ones add the power scheme GUID. True when a usable backup was found."""
        p = self._cap_backup_path()
        if not p or not os.path.exists(p):
            return False
        try:
            with open(p, encoding="utf-8") as f:
                parts = f.read().strip().split(",")
            saved = (int(parts[0]), int(parts[1]))
            if not all(v == 0 or SAVED_MHZ_MIN <= v <= SAVED_MHZ_MAX for v in saved):   # 0 = no cap
                raise ValueError(f"out of range: {parts}")
            self._cpu_cap_saved = saved
            self._cap_scheme = parts[2].strip().lower() if len(parts) > 2 and parts[2].strip() else None
            return True
        except Exception:
            log.exception("cap backup unreadable")
            return False

    def _recover_cpu_cap(self):
        """If the app was killed mid-game, undo the CPU cap left behind."""
        if self._cpu_cap_saved is None and not self._load_cap_backup():
            return
        self._cap_clear_pending = False
        if self._restore_cap():
            log.info("recovered CPU cap left by a previous run")
        else:
            self._cap_clear_pending = True        # the backup file stays; the loop keeps retrying
            log.error("cap recovery failed; will retry")
