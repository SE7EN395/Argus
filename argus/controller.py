"""Argus controller: fans, power and game boost. Owns all BIOS/sensor access on its own thread."""
import copy
import ctypes
import faulthandler
import logging
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from collections import deque

from argus import capabilities
from argus import cpu_info
from argus import display
from argus import game_profiles
from argus import hardware
import pythoncom
from argus import system_tools
from argus import why_hot
from argus.alerts import AlertMonitor
from argus.app_paths import LAUNCHER
from argus.control_constants import (AFTERBURNER_EXE, BOOST_LOG_S, BOOST_OVER_BASE, BOOST_SAMPLES, CALM_DT_S,
    CALM_MAX_C, CALM_N, CALM_PPT_BAND_W, CALM_TEMP_BAND_C, CALM_TICK_BATT_S,
    CALM_TICK_S, CONTROL_TAU_S, COOLER_CHECK_S, COOLER_RETRY_S, CRITICAL,
    CRITICAL_C, DRR_SETTLE_S, FANS_EVERY_N_TICKS, FAN_WRITE_FAILS_RELEASE, FLUSH_S,
    FREEZE_DUMP_S, FREEZE_REARM_S, GAME_END_GRACE_S, GAME_FAN_AUTO, GAME_FAN_MAX,
    HYSTERESIS_C, KEEPALIVE_S, LEAD_C_PER_W, LEAD_FAST_S, LEAD_SLOW_S,
    MAXFAN_EVERY_N_READS, MIN_FAN_LEVEL, MIN_TICK_GAP_S, MODE_AUTO, MODE_BIOS,
    MODE_MANUAL, MODE_TARGET, NO_WINDOW, RESTART_MAX, RESTART_PAUSE_S,
    RESTART_WINDOW_S, RESUME_ALERT_QUIET_S, RESUME_DEDUPE_S, RESUME_FALLBACK_S, RESUME_GAP_S,
    RESUME_QUIET_S, RETRY_S, REWRITE_S, SENSOR_STALE_S, SLOW_EVERY_N_TICKS,
    STAGE_LOG_S, STEP_DOWN, SUBPROC_TIMEOUT_S, TELEMETRY_EVERY_N_TICKS, TICK_S,
    UI_STALL_LOG_S, UI_STALL_S, WATCHDOG_FROZEN_S, WATCHDOG_POLL_S, WATCHDOG_STALL_S,
    WHY_HOT_EVERY_S, WHY_HOT_MIN_SHARE, WHY_HOT_TOP_N, _GUID_RE, _HEX_RE)
from argus.fan_control import FanControl, PowerLead, curve_level
from argus.fps import FpsMeter, foreground_process_name
from argus.game_handling import GameHandling
from argus.games import GameDetector
from argus.governor import CpuCapGovernor, HeatGuard
from argus.hp_bios import HpBios, LEVEL_MAX
from argus.power_control import PowerControl
from argus.sensors import FastSensors
from argus.sessions import SessionRecorder
from argus.target_hold import TargetHold
from argus.system_tools import _system32, run_system_tool  # noqa: F401  (used by tools and tests)

log = logging.getLogger("argus")


def _awake_s():
    """Seconds the PC has been awake since boot (unlike time.monotonic, sleep is not counted)."""
    t = ctypes.c_ulonglong()
    if not ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(t)):
        return time.monotonic()
    return t.value / 1e7


def _stack_of(ident):
    """The current Python stack of a thread, as text."""
    frame = sys._current_frames().get(ident)
    return "".join(traceback.format_stack(frame)) if frame is not None else "(no stack available)"


class FanWatchdog(threading.Thread):
    """Independent safety net: if the control loop goes silent while it was driving the fans (a hung
    WMI call, a deadlock), hand the fans back to the BIOS from this thread's own COM apartment.
    HpBios is single-thread, so it is created here, never shared with the control loop."""

    def __init__(self, ctrl):
        super().__init__(name="fan-watchdog", daemon=True)
        self.ctrl = ctrl
        self._halt = threading.Event()
        self._done_for = None        # the heartbeat value we already released for
        self.releases = 0
        self._last_check = None      # (monotonic, awake seconds) of the previous check
        self._dump_file = None
        self._armed_t = -1e9

    def _arm_freeze_dump(self):
        """Keep a C-level timer armed. If the whole process stops answering while the PC is awake, it
        writes every thread's stack without needing the GIL (a log call could not)."""
        now = time.monotonic()
        path = getattr(self.ctrl, "_state_path", None)
        if Controller._dry() or not path or now - self._armed_t < FREEZE_REARM_S:
            return
        self._armed_t = now
        try:
            if self._dump_file is None:
                self._dump_file = open(os.path.join(os.path.dirname(path), "freeze_stacks.txt"), "a",
                                       encoding="utf-8")
            faulthandler.dump_traceback_later(FREEZE_DUMP_S, file=self._dump_file)
        except Exception:
            log.exception("freeze dump could not be armed")
            self._armed_t = 1e18

    def halt(self):
        self._halt.set()

    def run(self):
        pythoncom.CoInitialize()
        bios = None
        try:
            while not self._halt.wait(WATCHDOG_POLL_S):
                try:
                    self._arm_freeze_dump()
                    bios = self.check(bios)
                except Exception:
                    log.exception("fan watchdog check failed")
                    bios = None
        finally:
            bios = None
            if self._dump_file is not None:
                faulthandler.cancel_dump_traceback_later()
                self._dump_file.close()
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    def check(self, bios=None):
        """One look at the control loop. Returns the watchdog's own BIOS object (created on first need)."""
        c = self.ctrl
        now = time.monotonic()
        awake = _awake_s()
        prev, self._last_check = self._last_check, (now, awake)
        if c._stop_evt.is_set() or self._halt.is_set():
            return bios
        # Asleep or the whole process stopped: this thread did not run either (or Windows just said "resumed").
        gap = 0.0 if prev is None else now - prev[0]
        slept = c._resume_signal.is_set() or (prev is not None and gap - (awake - prev[1]) > WATCHDOG_FROZEN_S)
        frozen = not slept and gap > WATCHDOG_FROZEN_S      # awake, yet this thread did not run either
        st = c.snapshot()
        beat = st.get("mt")
        if not st.get("ready") or beat is None or st.get("target") is None:
            return bios                     # not driving the fans (or not started): nothing to rescue
        if time.monotonic() - beat < WATCHDOG_STALL_S or self._done_for == beat:
            return bios
        if bios is None:
            bios = HpBios()
        try:
            bios.release_to_bios()
        except Exception:
            log.exception("fan watchdog could not release the fans (will retry)")
            return None
        self._done_for = beat
        self.releases += 1
        c._last_written = None              # when the loop wakes up it re-asserts its levels
        if slept:
            log.info("after sleep (%.0f s): the watchdog handed the fans back to the BIOS",
                     time.monotonic() - beat)
        elif frozen:
            log.warning("the whole process stopped for %.0f s while the PC was awake: the watchdog handed the "
                        "fans back to the BIOS (see freeze_stacks.txt)", time.monotonic() - beat)
        else:
            log.error("control loop silent for %.0f s: the watchdog handed the fans back to the BIOS\n"
                      "control thread was at:\n%s", time.monotonic() - beat, _stack_of(c.ident))
        return bios


class OffTickWorker(threading.Thread):
    """A daemon thread that runs `work()` whenever it is poked, one pass at a time, and never dies of a
    failing pass. The control tick only pokes it and never waits: slow system work (powercfg, display
    changes) happens here, so a stall cannot delay a fan decision or trip the FanWatchdog.

    `work` must take the NEWEST wish from shared state itself (latest wins): pokes that arrive while a
    pass runs coalesce into exactly one further pass."""

    def __init__(self, name, work):
        super().__init__(name=name, daemon=True)
        self._work = work
        self._cond = threading.Condition()
        self._dirty = False
        self._running = False
        self._halt = False
        self.passes = 0
        self.errors = 0

    def poke(self):
        with self._cond:
            self._dirty = True
            self._cond.notify_all()

    def wait_idle(self, timeout):
        """Wait until nothing is pending or running. True when idle (also when the worker has stopped
        with nothing running), False on timeout. Only ever called from a thread that may block."""
        with self._cond:
            self._cond.wait_for(lambda: self._halt or not (self._dirty or self._running), timeout)
            return not (self._dirty or self._running)

    def halt(self):
        with self._cond:
            self._halt = True
            self._cond.notify_all()

    def run(self):
        try:
            pythoncom.CoInitialize()
        except Exception:
            log.exception("%s: CoInitialize failed", self.name)
        try:
            while True:
                with self._cond:
                    self._cond.wait_for(lambda: self._dirty or self._halt)
                    if self._halt:
                        break
                    self._dirty = False
                    self._running = True
                try:
                    self._work()
                except Exception:
                    self.errors += 1
                    log.exception("%s: pass failed (the worker carries on)", self.name)
                finally:
                    with self._cond:
                        self.passes += 1
                        self._running = False
                        self._cond.notify_all()
        finally:
            with self._cond:
                self._halt = True
                self._cond.notify_all()
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


class Controller(FanControl, GameHandling, PowerControl, threading.Thread):
    def __init__(self, settings, support=None):
        super().__init__(name="fan-controller", daemon=True)
        self.support = support       # capabilities.Support; None = a known laptop (tests, tools)
        self.features = hardware.detect(support)
        self.ui_beat = None          # (monotonic, thread id) of the window's last pump
        self._ui_stall_t = -1e9
        self._boost_seen = 0
        self._boost_t = -1e9
        self._boost_sample = None
        self._reactivate_req = False
        self._cmds = queue.Queue()
        self._stop_evt = threading.Event()
        self._lock = threading.Lock()
        self._state = {"ready": False, "error": None}
        self.mode = settings.get("mode", MODE_AUTO)
        self.curve = [tuple(p) for p in settings["curve"]]
        self.curve_gpu = [tuple(p) for p in (settings.get("curve_gpu") or settings["curve"])]
        self.fans_linked = settings.get("fans_linked", True)
        self.tau = float(settings.get("ctrl_tau", CONTROL_TAU_S))
        self.step_down = int(settings.get("ramp_down", STEP_DOWN))
        self.hyst = float(settings.get("hysteresis", HYSTERESIS_C))
        self._auto_level2 = 0
        self.lead_cap = float(settings.get("ppt_lead_c", 6))     # max head-start in C; 0 = off
        self._lead_calc = PowerLead()
        self.target_c = float(settings.get("target_temp_c", 80))
        self._hold = TargetHold()
        self._hold_t = None
        self._lead = 0.0
        self._ema_cpu = None
        self._ema_gpu = None
        self._bench = False
        self._force_maxfan_read = False
        self._obey_after = 0.0       # watchdog stays quiet until then (fans still spinning down)
        self._obey_prev = None       # (fan levels, time) at the previous watchdog check
        self.battery = None
        self.manual = tuple(settings["manual"])        # (rpm1, rpm2)
        self.monitor_gpu = settings.get("monitor_gpu", True)
        self.game_boost = settings.get("game_boost", True)
        self.game_fan = settings.get("game_fan", GAME_FAN_MAX)
        self.game_perf = settings.get("game_perf", True)
        self.game_ab = settings.get("game_afterburner", False)
        self.ab_profile = int(settings.get("afterburner_profile", 1))
        self._ab_launched = False    # we started Afterburner for this game session
        self.battery_mode = settings.get("battery_mode", True)
        self.battery_refresh = settings.get("battery_refresh", True)
        self.battery_hz = int(settings.get("battery_hz", 60))
        self.ac_max_refresh = settings.get("ac_max_refresh", True)
        self.drr_status = None
        data_dir = os.path.dirname(settings.get('_state_path') or LAUNCHER)
        self._drr_flag = os.path.join(data_dir, 'drr_unsupported.txt')
        self._drr_unsupported = self._drr_known_unsupported()
        self._drr_unavail_logged = False      # 'dynamic refresh unavailable' is logged once per run
        self._boost_suppressed = None    # game for which 'Restore everything' switched boost off
        self.recorder = SessionRecorder(os.path.join(data_dir, 'sessions'))
        self.alerter = AlertMonitor()
        self.alerter.enabled = settings.get('alerts_enabled', True)
        self._alerts = []          # recent alerts for the UI: dicts with 'seq'
        self._alert_seq = 0
        self._session_done = None  # (seq, path) of the last finished session
        self._session_seq = 0
        self.game_cpu_cap = int(settings.get("game_cpu_cap_mhz", 0))   # 0 = no cap
        self.game_cpu_max_pct = int(settings.get("game_cpu_max_pct", 0))   # 0 = leave Max processor state alone
        self.profiles = game_profiles.clean_all(settings.get("game_profiles"))
        self._profile = None         # the active per-game profile (dict) while boosting, else None
        self._profile_key = None
        self.gov_enabled = bool(settings.get("game_governor", True))
        self.gov_limit = float(settings.get("temp_limit_c", 88))
        self.gov_floor = int(settings.get("cap_floor_mhz") or cpu_info.default_floor_mhz())
        self._gov = CpuCapGovernor(self.gov_limit, self.gov_floor, self.game_cpu_cap)
        self.fps = FpsMeter()
        self.guard_enabled = bool(settings.get("heat_guard", True))
        self._guard = HeatGuard(float(settings.get("heat_guard_c", 92)),
                                int(settings.get("heat_guard_floor_mhz") or cpu_info.default_floor_mhz()), 0,
                                base_mhz=cpu_info.base_mhz())
        self._cap_now = 0            # CPU cap in force right now (0 = none)
        self.nvidia_sleep = settings.get("nvidia_sleep", True)
        self.nvsvc = None
        self._cpu_cap_saved = None   # PROCFREQMAX values (ac, dc) before we capped
        self._pct_saved = None       # Max processor state (AC %) before a game changed it
        self._pct_now = None         # the Max processor state this app is holding for a game (None = not ours)
        self._boost_saved = None     # AC boost mode before Cooler idle switched boost off (None = never changed)
        self._resume_signal = threading.Event()   # set by the Windows wake-from-sleep notification
        self._last_resume_t = -1e9
        self._state_path = settings.get("_state_path")   # remembers a refresh rate we lowered
        self._on_batt = None
        self.games = GameDetector(settings.get("game_exes", []), settings.get("game_dirs", []),
                                  settings.get("game_fullscreen", False))
        self._auto_level = 0
        self._critical = False
        self._last_written = None
        self._last_write_t = -1e9
        self._last_keepalive = -1e9
        self._last_unlock_t = -1e9
        self._released = False
        self._we_set_max = False
        self._ctrl_temp = None       # smoothed temperature the fans follow
        self._last_valid_cpu_t = time.monotonic()
        self._game = None            # name of detected game (None if none)
        self._game_seen_t = 0.0
        self._boosting = False
        self._perf_on = False        # we switched HP Performance mode on
        self._perf_want = False      # ...and the state we want; differs from the hardware after a failed switch
        self._perf_pending = False
        self._write_fails = 0        # consecutive failed set_fan_levels calls
        self._cap_scheme = None      # power scheme GUID the saved CPU cap values belong to
        self._pct_scheme = None
        # Cooler idle: hold Max processor state at idle_max_pct (AC) when no game boosts. Settings are written by
        # the tick thread only; the suppress flag is runtime-only ('Restore everything' sets it, a toggle clears it).
        self.cooler_idle = bool(settings.get("cooler_idle", False))
        self.idle_max_pct = self._clean_idle_pct(settings.get("idle_max_pct", 99))
        self._cooler_suppressed = False
        self._cooler_retry_t = -1e9
        self._cooler_check_t = -1e9
        self._stopping = False       # set at shutdown: every wish is then 'restore the user's own value'
        # "Why is it hot": one rate-limited daemon sampler per heat-guard cap (see _why_hot_start)
        self._why_sampler = None     # injectable (tests); None = why_hot.sample_cpu_times (never used in dry-run)
        self._why_kw = {}            # tests: sleep= / clock= / interval= for why_hot.measure
        self._why_last_t = -1e9
        self._why_thread = None
        self._why_result = None      # set by the thread (under _lock), consumed by the tick
        self._cap_clear_pending = False
        self._pct_restore_pending = False
        # Off-tick system work (see OffTickWorker). Thread ownership:
        #  * tick thread writes the WISHES below (under _off_lock) and pokes a worker; it never waits;
        #  * the power worker alone runs _cap_apply/_cap_clear/_max_state/_restore_* once started, so the
        #    bookkeeping (_cpu_cap_saved, _cap_scheme, _pct_saved, _pct_scheme, the two *_pending flags,
        #    _cap_now, _pct_now) has a single writer; the tick only reads single flags/ints (atomic);
        #  * the display worker alone runs _apply_refresh (drr_status, _drr_unsupported, _drr_unavail_logged).
        self._off_lock = threading.Lock()
        self._power_w = None
        self._display_w = None
        self._offtick_wait = False   # tests: a request returns only after the worker has finished it
        self._want_cap = 0           # wished CPU cap (0 = none) ...
        self._cap_why = ""
        self._cap_dirty = False      # ... not yet taken by the worker
        self._want_pct = None        # wished Max processor state (None = restore the user's own value)
        self._want_boost_off = False # wished with it: boost mode off (Cooler idle only)
        self._pct_dirty = False
        self._retry_req = False
        self._plan_check_req = False   # the tick asks the power worker to check the plan is still the one we changed
        self._refresh_job = None
        self._retry_t = -1e9
        self._crashes = []
        self._wd = None
        self._stage_fails = {}
        self._stage_perf = {}               # name -> [calls, total_s, max_s]: where the tick time goes
        self._stage_perf_log_t = time.monotonic()
        self._last_wall = time.time()
        self._tick_n = 0
        self._wake_evt = threading.Event()
        self._tick_dt = TICK_S              # seconds since the previous tick started (the real loop sets it)
        self.ui_visible = True              # the window sets this; a hidden window allows slower, calmer ticks
        self._calm = deque(maxlen=CALM_N)   # recent (temp, ppt) while idle: steady and cool => slower ticks
        self._lead_calc_ppt = None
        self._fan_reads = 0
        self._fans = (None, None)
        self._maxfan = None
        if self._offtick_mode() == "wait":      # tests only: the whole suite through the worker path
            self._start_workers(wait=True)

    # ---- off-tick workers -------------------------------------------------------
    @staticmethod
    def _offtick_mode():
        """'1' = slow system work runs on worker threads (the default for the real app), 'wait' = the same
        but every request waits for its worker (tests), '' = inline on the caller (dry-run default).
        ARGUS_OFFTICK=0 switches the workers off; =1 or =wait forces them on."""
        v = os.environ.get("ARGUS_OFFTICK", "")
        if v == "0":
            return ""
        if v in ("1", "wait"):
            return v
        return "" if Controller._dry() else "1"

    def _start_workers(self, wait=False):
        if wait:
            self._offtick_wait = True
        if self._power_w is None or not self._power_w.is_alive():
            self._power_w = OffTickWorker("argus-power", self._power_pass)
            self._power_w.start()
        if self._display_w is None or not self._display_w.is_alive():
            self._display_w = OffTickWorker("argus-display", self._display_pass)
            self._display_w.start()

    def _stop_workers(self, timeout=3.0):
        for w in (self._display_w, self._power_w):
            if w is not None:
                w.halt()
        for w in (self._display_w, self._power_w):
            if w is not None and w is not threading.current_thread():
                w.join(timeout)

    def _display_active(self):
        w = self._display_w
        return w is not None and w.is_alive() and threading.current_thread() is not w

    def _request_refresh(self):
        if not self._may_write():
            return
        if not self._display_active():
            self._apply_refresh()
            return
        snap = {"saving": self._saving(), "on_batt": self._on_batt, "battery_refresh": self.battery_refresh,
                "hz": self.battery_hz, "ac_max_refresh": self.ac_max_refresh}
        with self._off_lock:
            self._refresh_job = snap                  # latest wins: an older one that has not started is replaced
        self._display_w.poke()
        if self._offtick_wait:
            self._display_w.wait_idle(30)

    def _display_pass(self):
        with self._off_lock:
            job, self._refresh_job = self._refresh_job, None
        if job is not None:
            self._apply_refresh(job)

    # ---- API for the GUI thread -------------------------------------------
    def send(self, name, value=None):
        try:
            value = copy.deepcopy(value)      # the GUI thread may keep editing its lists/dicts
        except Exception:
            log.exception("command %s: value could not be copied", name)
            return
        self._cmds.put((name, value))

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    def stop(self, timeout=25):
        self._stop_evt.set()
        self._wake_evt.set()
        self.join(timeout)

    # ---- controller thread --------------------------------------------------
    def run(self):
        pythoncom.CoInitialize()
        try:
            self.bios = hardware.open_fans(self.support, HpBios)
            if self.support is not None:
                self.bios = capabilities.GuardedBios(self.bios, self.support, MIN_FAN_LEVEL)
        except Exception as e:
            log.exception("init failed")
            self._publish(error=f"Cannot access HP BIOS fan interface: {e}")
            return
        # Start from a known HP thermal mode: this also makes sure the BIOS accepts fan speeds.
        self._safe(lambda: self.bios.set_hp_mode(False))
        from argus.nvservice import NvidiaServiceManager
        self.nvsvc = NvidiaServiceManager(enabled=self.nvidia_sleep and self.features.nvidia and self._may_write())
        self.nvsvc.start()
        try:
            from argus.battery import BatteryInfo
            self._battery_reader = BatteryInfo()
        except Exception:
            log.exception("battery info unavailable")
            self._battery_reader = None
        self.sensors = FastSensors()
        self.sensors.use_amd = self.features.amd_cpu
        self.sensors.start()
        self.sensors.ready.wait(5)
        self._safe(self._recover_cpu_cap)
        self._safe(self._recover_max_state)
        if self._offtick_mode():
            # After the (synchronous) startup recovery, so the workers become the only users of the power plan.
            self._safe(self._start_workers)
        if self.cooler_idle:
            self._safe(lambda: self._req_max_state(self._boosting))     # after recovery and the workers
        self._last_wall = time.time()
        self._wd = FanWatchdog(self)
        self._wd.start()
        try:
            while not self._stop_evt.is_set():
                try:
                    self._loop()
                except Exception as e:
                    log.exception("controller crashed")
                    self._publish(error=f"Controller error: {e}")
                    if self._stop_evt.is_set() or not self._may_restart():
                        log.error("control loop not restarted")
                        break
                    log.warning("restarting the control loop")
                    self._release_fans()                    # fans safe in the BIOS's hands meanwhile
                    self._last_written = None
                    self._released = False
                    self._obey_prev = None
                    self._stop_evt.wait(RESTART_PAUSE_S)
        finally:
            self._shutdown()

    def _ui_watch(self, now):
        """Record where the UI thread is while it is stalled (a log line written after the stall can't)."""
        beat = self.ui_beat
        if beat is None:
            return
        late = now - beat[0] - beat[2]           # beyond the pump's own interval
        if UI_STALL_S < late < 60 and now - self._ui_stall_t >= UI_STALL_LOG_S:
            self._ui_stall_t = now
            log.warning("UI thread stalled for %.1f s so far, at:\n%s", late, _stack_of(beat[1]))

    def _may_write(self):
        """False on a laptop Argus may only monitor: no fan, power plan, display or service changes."""
        return self.support is None or self.support.can_control()

    def _may_restart(self):
        now = time.monotonic()
        self._crashes = [t for t in self._crashes if now - t < RESTART_WINDOW_S] + [now]
        return len(self._crashes) <= RESTART_MAX

    def _loop(self):
        """Fixed-rate ticks: the next one is due `period` after the previous one STARTED (not after it
        finished), so a slow stage no longer stretches the period. A late tick is run at once, never
        bursted to catch up."""
        due = last = time.monotonic()
        while not self._stop_evt.is_set():
            start = time.monotonic()
            self._tick_dt = min(3.0, max(TICK_S / 2, start - last)) if self._tick_n else TICK_S
            last = start
            self._tick()
            self._tick_n += 1
            due += self._tick_period()
            now = time.monotonic()
            if due < now + MIN_TICK_GAP_S:
                due = now + MIN_TICK_GAP_S         # never back-to-back ticks (slow BIOS / timeouts)
            if self._wake_evt.wait(due - now):
                self._wake_evt.clear()
                due = time.monotonic()

    def _tick_period(self):
        """TICK_S normally. Slower only when nothing is going on: window hidden, no game, not critical,
        a manual/auto/BIOS mode (not target-hold), and the temperature AND power have been cool and steady
        for several ticks. Any change makes the very next tick fast again."""
        try:
            if self.ui_visible or self._game or self._boosting or self._critical or self._bench or self.mode == MODE_TARGET:
                self._calm.clear()
                return TICK_S
            t, w = self._ema_cpu, self._lead_calc_ppt
            if t is None:
                self._calm.clear()
                return TICK_S
            self._calm.append((t, w))
            if len(self._calm) < self._calm.maxlen:
                return TICK_S
            temps = [a for a, _ in self._calm]
            ppts = [b for _, b in self._calm if b is not None]
            if max(temps) >= CALM_MAX_C or max(temps) - min(temps) > CALM_TEMP_BAND_C                     or (ppts and max(ppts) - min(ppts) > CALM_PPT_BAND_W):
                return TICK_S
            return CALM_TICK_BATT_S if self._on_batt else CALM_TICK_S
        except Exception:
            return TICK_S

    def wake(self):
        """Cut a slow tick short (the window was just shown): the next tick runs now."""
        self.ui_visible = True
        self._wake_evt.set()

    def _stage(self, name, fn, default=None):
        """One step of a tick: a failure is logged and skipped, never allowed to end the control loop."""
        t0 = time.perf_counter()
        try:
            return fn()
        except Exception:
            n = self._stage_fails[name] = self._stage_fails.get(name, 0) + 1
            if n <= 3 or n % 120 == 0:
                log.exception("control loop step %r failed (%d times)", name, n)
            return default
        finally:
            try:
                self._note_stage(name, time.perf_counter() - t0)
            except Exception:
                pass

    def _note_stage(self, name, dt):
        """Cheap per-stage timing; a one-line summary of the slowest stages goes to the log every 10 min."""
        p = self._stage_perf.get(name)
        if p is None:
            p = self._stage_perf[name] = [0, 0.0, 0.0]
        p[0] += 1
        p[1] += dt
        if dt > p[2]:
            p[2] = dt
        now = time.monotonic()
        if now - self._stage_perf_log_t >= STAGE_LOG_S:
            self._stage_perf_log_t = now
            top = sorted(self._stage_perf.items(), key=lambda kv: -kv[1][2])[:4]
            log.info("tick stage timings (avg/max ms): " + ", ".join(
                f"{n} {v[1] / v[0] * 1000:.1f}/{v[2] * 1000:.0f}" for n, v in top))
            self._stage_perf = {}

    def _tick(self):
        tick = self._tick_n
        wall = time.time()
        gap = wall - self._last_wall
        signalled = self._resume_signal.is_set()
        if signalled:
            self._resume_signal.clear()
        if signalled or gap > RESUME_FALLBACK_S:
            if time.monotonic() - self._last_resume_t > RESUME_DEDUPE_S:
                self._last_resume_t = time.monotonic()
                self._stage("resume", lambda: self._on_resume(gap))
        elif gap > RESUME_GAP_S:
            # No wake event: the PC did not sleep, this program was starved of CPU. Fan control
            # is still valid (the watchdog catches a real BIOS dropout), so do not re-assert it.
            log.info("control loop stalled for %.0f s (heavy CPU load?), not a sleep", gap)
        self._last_wall = wall
        self._stage("commands", self._drain_commands)

        def sensor_flags():
            self.sensors.watch_gpu = self.monitor_gpu      # passive: never wakes the GPU
            self.sensors.gaming = bool(self._game)         # GPU is busy while gaming anyway
            self.sensors.economy = bool(self._on_batt) and not self._game   # battery: sample ~1/s, not 5/s
        self._stage("sensor flags", sensor_flags)
        economy = bool(self._on_batt) and not self._game
        s = self._stage("sensors", self.sensors.get) or \
            {"cpu": None, "cpu_t": -1e9, "gpu": None, "gpu_t": -1e9}
        now = time.monotonic()
        self._stage("ui watch", lambda: self._ui_watch(now))
        self._stage("boost watch", lambda: self._boost_watch(s, now))
        # Sample age counts directly: the CPU reading is dropped, and the fans handed back (_decide),
        # SENSOR_STALE_S after the last good sample - not that long plus another timeout.
        cpu = s["cpu"] if (s["cpu"] is not None and now - s["cpu_t"] < SENSOR_STALE_S) else None
        gpu = s["gpu"] if ((self.monitor_gpu or self._game)
                           and s["gpu"] is not None and now - s["gpu_t"] < SENSOR_STALE_S) else None
        if cpu is not None:
            self._last_valid_cpu_t = s["cpu_t"]
        alpha = 1 - math.exp(-self._tick_dt / max(0.5, self.tau))
        hottest = max((t for t in (cpu, gpu) if t is not None), default=None)
        if hottest is not None:
            self._ctrl_temp = hottest if self._ctrl_temp is None else \
                self._ctrl_temp + alpha * (hottest - self._ctrl_temp)
        else:
            self._ctrl_temp = None
        if cpu is not None:
            self._ema_cpu = cpu if self._ema_cpu is None else self._ema_cpu + alpha * (cpu - self._ema_cpu)
        else:
            self._ema_cpu = None          # never govern or guard on a frozen temperature
        if gpu is not None:
            self._ema_gpu = gpu if self._ema_gpu is None else self._ema_gpu + alpha * (gpu - self._ema_gpu)
        else:
            self._ema_gpu = None
        self._lead_calc_ppt = s.get("ppt")
        self._lead = self._stage("lead", lambda: self._lead_calc.update(s.get("ppt"), self._tick_dt, self.lead_cap), 0.0)
        calm = self._tick_dt >= CALM_DT_S          # ticks are slow: run the slow work every tick, not every Nth
        if tick % SLOW_EVERY_N_TICKS == 0 or calm:
            self._stage("power", self._update_power)
            self._stage("game", self._update_game)
            self._stage("fps", self._fps_follow)
            self._stage("retry", lambda: self._retry_pending(now))
        if (tick % (SLOW_EVERY_N_TICKS * 2) == 0 or calm) and self._battery_reader:
            self.battery = self._safe(self._battery_reader.read)
        if tick % (FANS_EVERY_N_TICKS * (3 if economy else 1)) == 0 or calm:
            self._fans = self._safe(lambda: self.bios.fan_levels()) or (None, None)
            if self._fan_reads % MAXFAN_EVERY_N_READS == 0 or self._force_maxfan_read:
                self._force_maxfan_read = False
                self._maxfan = self._stage("max fan", lambda: self._guard_max_fan(self._safe(lambda: self.bios.max_fan())))
            self._fan_reads += 1
            self._stage("bios check", lambda: self._check_bios_obeys(self._fans, self._maxfan))
        fans, maxfan = self._fans, self._maxfan
        if self._boosting:
            self._gov.note_clock(s.get("cpu_mhz"), s.get("cpu_base_mhz"))
        self._stage("govern", lambda: self._govern(now))
        self._stage("why hot", self._why_hot_poll)
        target = self._stage("decide", lambda: self._decide(s.get("cpu_source") or "ACPI"))
        self._stage("apply", lambda: self._apply(target))
        fps_now = self._stage("fps value", self.fps.value)
        if self.recorder.active:
            self._stage("recorder", lambda: self.recorder.add(
                cpu=cpu, gpu=gpu, cpu_w=s.get('ppt'), gpu_w=s.get('gpu_w'),
                fan1=None if fans[0] is None else fans[0] * 100,
                fan2=None if fans[1] is None else fans[1] * 100,
                boost=self._boosting, perf=self._perf_on, battery=bool(self._on_batt),
                fans_max=bool(target and target[0] >= LEVEL_MAX),
                gpu_thermal=s.get('gpu_thermal'),
                cpu_mhz=s.get('cpu_mhz'), gpu_mhz=s.get('gpu_mhz'), fps=fps_now,
                cpu_free=self._boosting and not self._cap_now and self._pct_now == 100 and not self._on_batt))
        # "controlling" = we would be driving the fans (even if the sensor loss just handed them back)
        would_control = self.mode != MODE_BIOS or self._boosting or self._bench
        self._stage("alerts", lambda: self._raise_alerts(self.alerter.check(
            ctrl_temp=self._ctrl_temp, cpu=cpu, gpu=gpu, fan1=fans[0], fan2=fans[1],
            controlling=would_control, cpu_source=s.get('cpu_source'))))
        if self._boosting and tick % TELEMETRY_EVERY_N_TICKS == 0:
            log.info("game telemetry: cpu=%s (smoothed %.1f) ppt=%sW gpu=%s fans=%s target=%s "
                     "perf=%s maxfan=%s", cpu, self._ctrl_temp or -1, s.get("ppt"), gpu, fans,
                     target, self._perf_on, maxfan)
        self._stage("publish", lambda: self._publish(
            ready=True, error=None, cpu=cpu, gpu=gpu, ppt=s.get("ppt"),
            cpu_source=s.get("cpu_source"), ctrl_temp=self._ctrl_temp,
            gpu_awake=s.get("gpu_awake"),
            nv_service=self.nvsvc.state if self.nvsvc else None,
            drr_status=self.drr_status,
            gpu_name=s.get("gpu_name"),
            cpu_mhz=s.get("cpu_mhz"), gpu_mhz=s.get("gpu_mhz"), max_state=self._pct_now,
            cooler_idle=self._cooler_holding(),
            cooler_idle_suppressed=bool(self.cooler_idle and self._cooler_suppressed),
            fps=fps_now,
            fan1=fans[0], fan2=fans[1], maxfan=maxfan,
            mode=self.mode, target=target, target_c=self.target_c,
            profile=((self._profile or {}).get("name") or self._profile_key),
            cap_mhz=self._cap_now, gov_lowered=self._gov.lowered,
            guard_mhz=(self._guard.cap if not self._boosting else 0),
            critical=self._critical, game=self._game,
            boosting=self._boosting, perf=self._perf_on,
            on_battery=self._on_batt, battery_saving=self._saving(),
            game_on_battery=bool(self._boosting and self._on_batt),
            alerts=list(self._alerts), session_done=self._session_done,
            recording=self.recorder.active, gpu_w=s.get('gpu_w'), gpu_util=s.get('gpu_util'),
            battery=self.battery, ctrl_cpu=self._ema_cpu, ctrl_gpu=self._ema_gpu,
            fans_linked=self.fans_linked, bench=self._bench, lead_c=self._lead,
            t=time.time(), mt=time.monotonic()))

    def _retry_pending(self, now):
        """Undo steps that failed once (BIOS busy, powercfg timed out) are tried again, so Performance
        mode, a CPU cap or a raised Max processor state cannot be left behind by one hiccup.
        Cooler idle that could not be applied (plan unreadable, powercfg failed) is asked for again, at most
        once a minute."""
        if (self._cooler_active() and not self._boosting and self._pct_now != self.idle_max_pct
                and now - self._cooler_retry_t >= COOLER_RETRY_S):
            self._cooler_retry_t = now
            self._req_max_state(False)
        if (self._cooler_active() and not self._boosting and self._pct_saved is not None
                and now - self._cooler_check_t >= COOLER_CHECK_S):
            # Cooler idle is holding the value: has the user switched to another power plan (or deleted ours)?
            self._cooler_check_t = now
            if self._power_active():
                with self._off_lock:
                    self._plan_check_req = True
                self._power_w.poke()              # the worker checks; the tick does not wait
                if self._offtick_wait:            # (test mode only: requests are synchronous)
                    self._power_w.wait_idle(30)
            elif self._plan_changed():
                self._req_max_state(False)
        if not (self._perf_pending or self._cap_clear_pending or self._pct_restore_pending):
            return
        if now - self._retry_t < RETRY_S:
            return
        self._retry_t = now
        if self._perf_pending:
            self._set_perf(self._perf_want)
        if self._power_active():
            if self._pct_restore_pending or self._cap_clear_pending:
                with self._off_lock:
                    self._retry_req = True
                self._power_w.poke()          # the worker retries; the tick does not wait
                if self._offtick_wait:
                    self._power_w.wait_idle(30)
            return
        if self._pct_restore_pending:
            self._max_state(False)
        if self._cap_clear_pending:
            self._cap_clear()

    def note_resume(self):
        """Called from the Windows session watcher thread when the PC wakes from sleep."""
        self._resume_signal.set()

    def _on_resume(self, gap):
        """The loop was frozen (sleep/hibernate): the EC has forgotten manual fan control and
        the power source or display may have changed. Re-assert everything now instead of
        waiting for the watchdog to notice."""
        log.info("resumed from sleep%s: re-asserting fan control",
                 f" after {gap:.0f} s" if gap >= RESUME_GAP_S else "")
        self.recorder.event('power', 'Resumed from sleep')
        self._last_written = None
        self._last_keepalive = -1e9      # forces the HP-mode keep-alive on the next apply
        self._last_unlock_t = -1e9
        self._released = False
        self._on_batt = None             # re-read the power source and refresh rate
        self._ctrl_temp = None           # old smoothed temperature is meaningless now
        self._ema_cpu = self._ema_gpu = None
        self._lead_calc.reset()
        self._lead = 0.0
        self._last_valid_cpu_t = time.monotonic()
        # The EC has dropped manual fan control during sleep: the watchdog is expected to see it. Stay quiet
        # for a while, forget the pre-sleep fan reading, and let the sensors start afresh.
        now = time.monotonic()
        self._last_resume_t = now
        self._obey_after = max(self._obey_after, now + RESUME_QUIET_S)
        self._obey_prev = None
        reinit = getattr(self.sensors, "request_reinit", None) if getattr(self, "sensors", None) else None
        if callable(reinit):
            try:
                reinit()
            except Exception:
                log.exception("sensor re-init request failed")

    def _safe(self, fn):
        try:
            return fn()
        except Exception:
            log.exception("%s failed", getattr(fn, "__name__", fn))
            return None

    def _drain_commands(self):
        while True:
            try:
                name, value = self._cmds.get_nowait()
            except queue.Empty:
                return
            try:
                self._handle_command(name, value)
            except Exception:
                log.exception("command %r failed", name)

    def _handle_command(self, name, value):
        if name == "mode":
            self.mode = value
            self._last_written = None
            self._released = False
            self._hold.reset()
            if value == MODE_AUTO:
                self._auto_level = 0
        elif name == "target_temp":
            self.target_c = float(value)
        elif name == "curve":
            self.curve = [tuple(p) for p in value]
        elif name == "manual":
            self.manual = tuple(value)
        elif name == "monitor_gpu":
            self.monitor_gpu = bool(value)
        elif name == "maxfan":
            try:
                self.bios.set_max_fan(bool(value))
                self._we_set_max = bool(value)
                self._force_maxfan_read = True
                self._obey_after = time.monotonic() + self.MAXFAN_SETTLE_S
            except Exception:
                log.exception("set_max_fan failed")
        elif name == "game_boost":
            self.game_boost = bool(value)
            self._last_written = None
            if not self.game_boost:
                self._end_boost()
        elif name == "game_fan":
            self.game_fan = value
            self._last_written = None
        elif name == "game_perf":
            self.game_perf = bool(value)
            if self._boosting:
                self._set_perf(self._effective()["perf"] and not self._saving())
        elif name == "battery_mode":
            self.battery_mode = bool(value)
            self._on_batt = None          # re-evaluate on next tick
            self._last_written = None
        elif name == "battery_refresh":
            self.battery_refresh = bool(value)
            self._on_batt = None
        elif name == "curve_gpu":
            self.curve_gpu = [tuple(p) for p in value]
        elif name == "fans_linked":
            self.fans_linked = bool(value)
        elif name == "tuning":
            self.tau = float(value.get("ctrl_tau", self.tau))
            self.step_down = int(value.get("ramp_down", self.step_down))
            self.hyst = float(value.get("hysteresis", self.hyst))
            self.lead_cap = float(value.get("ppt_lead_c", self.lead_cap))
        elif name == "ab_profile":
            self.ab_profile = int(value)
        elif name == "bench":
            self._bench = bool(value)
            if self.nvsvc:
                self.nvsvc.set_needed(self._bench or bool(self._game))
            self._last_written = None
            if self._bench:
                self._set_perf(True)
            elif not (self._boosting and self._effective()["perf"] and not self._saving()):
                self._set_perf(False)
        elif name == "alerts_enabled":
            self.alerter.enabled = bool(value)
        elif name == "nvidia_sleep":
            self.nvidia_sleep = bool(value)
            if self.nvsvc:
                self.nvsvc.set_enabled(self.nvidia_sleep and self.features.nvidia and self._may_write())
        elif name == "nv_control_panel":
            if self.nvsvc:
                self.nvsvc.open_control_panel()
        elif name == "game_cpu_cap":
            old = self._effective()
            self.game_cpu_cap = int(value)
            if self._boosting:
                self._reapply_cpu(old)
        elif name == "game_cpu_max_pct":
            old = self._effective()
            self.game_cpu_max_pct = int(value)
            if self._boosting:
                self._reapply_cpu(old)
        elif name == "game_afterburner":
            self.game_ab = bool(value)
            if self._boosting:
                self._afterburner(self._effective()["ab"])
        elif name == "profiles":
            self.profiles = game_profiles.clean_all(value)
            if self._boosting:
                key, prof = self._resolve_profile()
                self._switch_profile(key, prof)
        elif name == "gov":
            old = self._effective()
            self.gov_enabled = bool(value.get("game_governor", self.gov_enabled))
            self.gov_limit = float(value.get("temp_limit_c", self.gov_limit))
            self.gov_floor = int(value.get("cap_floor_mhz", self.gov_floor))
            if self._boosting:
                self._reapply_cpu(old)
        elif name == "heat_guard":
            self.guard_enabled = bool(value.get("heat_guard", self.guard_enabled))
            holding = bool(self._guard.cap) and not self._boosting
            self._guard.reset(limit_c=value.get("heat_guard_c", self._guard.limit_c),
                              floor_mhz=value.get("heat_guard_floor_mhz", self._guard.floor))
            if holding:
                self._req_cap(0)              # new limit or switched off: start again from no cap
                log.info("heat guard settings changed: cap lifted")
        elif name == "cooler_idle":
            was = self.cooler_idle
            self.cooler_idle = bool(value.get("cooler_idle", self.cooler_idle))
            self.idle_max_pct = self._clean_idle_pct(value.get("idle_max_pct", self.idle_max_pct))
            if self.cooler_idle != was:
                self._cooler_suppressed = False      # the user toggled it: 'Restore everything' no longer holds it off
            log.info("cooler idle %s (max processor state %d%% on AC)", "on" if self.cooler_idle else "off",
                     self.idle_max_pct)
            if not self._boosting:                   # in a game its own value holds; the idle one follows the game
                self._req_max_state(False)
        elif name == "allow_model":
            if self.support is not None and str(value).upper() == self.support.board:
                self.support.confirmed = True
                log.info("the user allowed Argus to control board %s", self.support.board)
                self._last_written = None
                self._on_batt = None
                if self.nvsvc:
                    self.nvsvc.set_enabled(self.nvidia_sleep)
                if not self._boosting:
                    self._req_max_state(False)
        elif name == "restore_all":
            self._restore_all()
        elif name == "game_exes":
            self.games.configure(extra_exes=value)
        elif name == "game_dirs":
            self.games.configure(extra_dirs=value)
        elif name == "game_fullscreen":
            self.games.configure(detect_fullscreen=bool(value))

    def _restore_all(self):
        """Undo everything this app does to the machine, right now (fans, max-fan lock, Performance
        mode, CPU cap, Afterburner, NVIDIA service). The saved settings are untouched, except that
        the mode goes to HP Default. Game Boost stays off for the game that is running now."""
        log.info("restore everything requested")
        self.recorder.event('restore', 'Restore everything to HP defaults')
        self.mode = MODE_BIOS
        self._bench = False
        if self._we_set_max or self._safe(self.bios.max_fan):
            self._safe(lambda: self.bios.set_max_fan(False))
            self._we_set_max = False
        self._boost_suppressed = self._game
        self._cooler_suppressed = True   # runtime only: the user's Max processor state stays theirs until they toggle it
        self._end_boost()                # Performance mode off, Afterburner closed, CPU cap removed, Max state restored
        if self.nvsvc:
            self.nvsvc.hold(30)          # NVIDIA's service running, as shipped
        self._last_written = None
        self._released = False
        self._force_maxfan_read = True
        self._obey_after = time.monotonic() + self.MAXFAN_SETTLE_S

    # ---- battery mode -------------------------------------------------------
    def _saving(self):
        return bool(self.battery_mode and self._on_batt)

    def _read_lowered(self):
        try:
            with open(self._state_path, encoding="utf-8") as f:
                return int(f.read().strip() or 0)
        except (OSError, ValueError, TypeError):
            return 0

    def _write_lowered(self, hz):
        if not self._state_path:
            return
        try:
            with open(self._state_path, "w", encoding="utf-8") as f:
                f.write(str(hz))
        except OSError:
            log.exception("state write failed")

    def _update_power(self):
        batt = self._safe(display.on_battery)
        if batt is None or batt == self._on_batt:
            return
        self._on_batt = batt
        log.info("power source: %s", "battery" if batt else "AC")
        self.recorder.event('power', 'Unplugged (battery)' if batt else 'Charger connected')
        self._last_written = None
        # Game Mode follows the power source while a game is running: plugging in mid-launch
        # switches Performance + max fans on right away (applied this same tick).
        if self._boosting:
            self._set_perf(self._effective()["perf"] and not self._saving())
            if self._effective()["ab"] and not self._ab_launched and not batt:
                self._afterburner(True)
        self._request_refresh()

    DRR_RETRY_DAYS = 30

    def _drr_known_unsupported(self):
        """A previous run found that this screen ignores dynamic refresh: don't flicker the
        panel by trying again at every launch (retry once a month in case a driver update helps)."""
        try:
            return time.time() - os.path.getmtime(self._drr_flag) < self.DRR_RETRY_DAYS * 86400
        except OSError:
            return False

    def _remember_drr_unsupported(self):
        self._drr_unsupported = True
        try:
            with open(self._drr_flag, "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
        except OSError:
            log.exception("could not save the dynamic-refresh result")

    def _apply_refresh(self, snap=None):
        """Display refresh rate / dynamic refresh for the current power source. Slow (display enumeration,
        mode changes, a settle wait): with the worker running it is called from there, with `snap` = the
        inputs as the tick saw them."""
        if snap is None:
            snap = {"saving": self._saving(), "on_batt": self._on_batt, "battery_refresh": self.battery_refresh,
                    "hz": self.battery_hz, "ac_max_refresh": self.ac_max_refresh}
        dev = self._safe(display.internal_display)
        if not dev:
            return
        from argus import drr
        lowered_from = self._read_lowered()
        cur = self._safe(lambda: display.get_refresh(dev))
        if snap["saving"] and snap["battery_refresh"]:
            # Preferred: Windows Dynamic Refresh Rate (60 Hz idle, up to 144 Hz when anything moves).
            best = self._safe(lambda: display.max_refresh(dev))
            if best and cur and cur < best:
                self._safe(lambda: display.set_refresh(dev, best))
            if not self._drr_unsupported:
                rc = self._safe(lambda: drr.set_dynamic(True, snap["hz"]))
                st = self._safe(drr.state) or {}
                if rc == 0 and not st.get("dynamic"):
                    self._stop_evt.wait(DRR_SETTLE_S)       # the change may take a moment to show
                    st = self._safe(drr.state) or {}
                if st.get("dynamic"):
                    self.drr_status = "on"
                    self._write_lowered(0)
                    return
                if rc == 0 and st:
                    # Windows accepted the request and, after a wait, still reports it off: really
                    # unsupported. Don't retry (each try flickers the panel down to 60 Hz).
                    self._remember_drr_unsupported()
                else:
                    log.warning("dynamic refresh: request failed or state unreadable (rc=%s): not remembered", rc)
            # Not available on this panel: the user prefers smoothness, so stay at full refresh.
            self.drr_status = ("not supported by this screen; staying at "
                               + (f"{best} Hz" if best else "full refresh rate"))
            # Logged once per run of the app; every later unplug goes to DEBUG.
            log.log(logging.DEBUG if self._drr_unavail_logged else logging.INFO,
                    "dynamic refresh unavailable; keeping %s Hz on battery", best)
            self._drr_unavail_logged = True
            if best:
                self._safe(lambda: display.set_refresh(dev, best))
            self._write_lowered(0)
            return
        st = self._safe(drr.state) or {}
        if st.get("dynamic"):
            self._safe(lambda: drr.set_dynamic(False))     # charger: fixed full refresh rate
            cur = self._safe(lambda: display.get_refresh(dev))
        if snap["on_batt"] is False and snap["ac_max_refresh"]:
            # On the charger: run the panel at its highest refresh rate (144 Hz).
            best = self._safe(lambda: display.max_refresh(dev))
            if best and cur and cur < best:
                self._safe(lambda: display.set_refresh(dev, best))
            self._write_lowered(0)
        elif lowered_from:
            # Feature turned off while lowered: put back what we changed.
            if self._safe(lambda: display.set_refresh(dev, lowered_from)):
                self._write_lowered(0)

    OBEY_GRACE_S = 6        # fans need a few seconds to spin to a new speed
    OBEY_TOLERANCE = 5      # levels (x100 RPM)
    UNLOCK_COOLDOWN_S = 30

    def _shutdown(self):
        try:
            self.recorder.finish()
        except Exception:
            log.exception('session finish failed')
        if self._wd:
            self._wd.halt()
        # Fans first: everything below may be slow (powercfg, Afterburner) or fail.
        if self._release_fans():
            log.info("fans handed back to BIOS")
        else:
            log.error("release on shutdown failed")
        if self._perf_on or self._perf_pending:
            self._set_perf(False)
        self._afterburner(False)
        self._stopping = True               # no more wishes except 'the user's own value'
        self._cpu_cap(False)
        self._power_flush()                 # the power-plan worker restores; wait (bounded) before going on
        try:
            if self._we_set_max:
                self.bios.set_max_fan(False)
        except Exception:
            log.exception("max fan off failed")
        try:
            self.sensors.stop()
        except Exception:
            pass
        try:
            if self.nvsvc:
                self.nvsvc.stop_manager()      # restarts the NVIDIA service if we stopped it
        except Exception:
            log.exception("nvidia service restore failed")
        try:
            self.fps.stop()
        except Exception:
            log.exception("FPS stop failed")
        if self._wd:
            self._wd.join(3)
        self._stop_workers()
        self._publish(ready=False)

    def _raise_alerts(self, new):
        for a in new:
            self._alert_seq += 1
            a['seq'] = self._alert_seq
            self._alerts = (self._alerts + [a])[-20:]
            log.warning('ALERT %s: %s', a['title'], a['message'])
            self.recorder.event('alert', f"{a['title']}: {a['message']}")

    def _publish(self, **kw):
        with self._lock:
            self._state.update(kw)
