"""Controller hardening from the audit: loop isolation and restart, the independent fan watchdog,
power-plan restore correctness, retries after failed undo steps, sensor staleness, profile switches that
touch only what changed, dynamic-refresh bookkeeping and the shutdown order.
Run: python -m unittest discover -s tests
"""
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import display                                  # noqa: E402
from argus import drr                                      # noqa: E402
from argus import game_profiles as GP                      # noqa: E402
from test_controller import make, FakeBios      # noqa: E402
from test_controller_loop import LoopHarness, Sensors   # noqa: E402

GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"
OTHER = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"


def reset_dry():
    C.Controller.dry_calls.clear()
    C.Controller.dry_pct_calls.clear()
    C.Controller.dry_scheme_calls.clear()
    C.Controller.dry_pct_scheme_calls.clear()
    C.Controller.dry_pct_value = 99


def static(fn):
    return staticmethod(fn)


class Tmp(unittest.TestCase):
    """A controller with a private state folder, and the dry-run records cleared."""

    def setUp(self):
        reset_dry()
        self.c = make()
        self.dir = os.path.dirname(self.c._state_path)

    def cap_file(self):
        return os.path.join(self.dir, "cpu_cap_restore.txt")

    def pct_file(self):
        return os.path.join(self.dir, "max_state_restore.txt")


# ---- 1. commands: one bad command must not stop the others ----------------------------
class CommandIsolation(Tmp):
    def test_a_failing_command_does_not_block_the_next_ones(self):
        c = self.c
        c.send("curve", 5)                    # a list was expected: raises when applied
        c.send("target_temp", 66)
        c._drain_commands()
        self.assertEqual(c.target_c, 66.0)

    def test_send_copies_the_value(self):
        c = self.c
        data = [[40, 2000], [80, 5000]]
        c.send("curve", data)
        data[0][0] = 99
        data.append([90, 5500])
        name, value = c._cmds.get_nowait()
        self.assertEqual(value, [[40, 2000], [80, 5000]])
        self.assertRaises(queue.Empty, c._cmds.get_nowait)


# ---- 1. the tick stages and the restart ---------------------------------------------------
class LoopSurvival(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved_pause = C.RESTART_PAUSE_S
        C.RESTART_PAUSE_S = 0.05

    def tearDown(self):
        C.RESTART_PAUSE_S = self.saved_pause
        super().tearDown()

    def test_a_failing_stage_does_not_end_the_loop(self):
        c = self.start()

        def boom(*a, **k):
            raise RuntimeError("decide exploded")
        c._decide = boom
        t0 = c.snapshot()["t"]
        self.wait(lambda: c.snapshot()["t"] > t0 + 0.3, "the loop stopped publishing")
        self.assertTrue(c.is_alive())
        self.wait(lambda: self.bios.released, "no safe fallback (fans to BIOS) while decide fails")
        self.stop()

    def test_a_crashed_loop_is_restarted_after_releasing_the_fans(self):
        c = self.start()
        real = c._tick
        n = {"left": 2}

        def flaky():
            if n["left"] > 0:
                n["left"] -= 1
                raise RuntimeError("tick exploded")
            return real()
        c._tick = flaky
        self.wait(lambda: n["left"] == 0, "crashes did not happen")
        self.wait(lambda: c.snapshot().get("error") is None and c.snapshot().get("ready"), "never recovered")
        self.assertIn(("release",), self.bios.calls)
        self.assertTrue(c.is_alive())
        self.wait(lambda: not self.bios.released and self.bios.levels[0] > 0, "fans not re-asserted after restart")
        self.stop()

    def test_restarts_are_limited(self):
        c = self.start()

        def always():
            raise RuntimeError("tick exploded")
        c._tick = always
        self.wait(lambda: not c.is_alive(), "the controller kept restarting forever", timeout=10)
        self.assertIn("Controller error", c.snapshot().get("error") or "")
        self.assertEqual(len(c._crashes), C.RESTART_MAX + 1)
        self.assertTrue(self.bios.released)

    def test_old_crashes_do_not_count(self):
        c = make()
        now = time.monotonic()
        c._crashes = [now - C.RESTART_WINDOW_S - 5] * 10
        self.assertTrue(c._may_restart())


# ---- 2. subprocess helper ------------------------------------------------------------------
class SystemTools(unittest.TestCase):
    def test_system32_is_a_real_absolute_folder(self):
        d = C._system32()
        self.assertTrue(os.path.isabs(d))
        self.assertTrue(os.path.isdir(d))
        self.assertTrue(d.lower().endswith("system32"))

    def test_tools_run_by_absolute_path_with_a_timeout(self):
        with mock.patch.object(C.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="")) as run:
            C.run_system_tool("powercfg.exe", ["/getactivescheme"])
        args, kw = run.call_args
        self.assertTrue(os.path.isabs(args[0][0]))
        self.assertEqual(os.path.basename(args[0][0]).lower(), "powercfg.exe")
        self.assertTrue(0 < kw["timeout"] <= 30)

    def test_a_timeout_is_a_failure_not_a_hang(self):
        with mock.patch.object(C.subprocess, "run", side_effect=subprocess.TimeoutExpired("powercfg", 12)):
            self.assertIsNone(C.run_system_tool("powercfg.exe", []))
            self.assertFalse(C.Controller._afterburner_running())
            self.assertIsNone(C.Controller._query_ac_dc("PROCFREQMAX", GUID))

    def test_afterburner_is_still_open_when_taskkill_times_out(self):
        c = make()
        c._ab_launched = True
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.subprocess, "run", side_effect=subprocess.TimeoutExpired("taskkill", 12)):
            c._afterburner(False)
        self.assertTrue(c._ab_launched, "forgot that Afterburner is still ours to close")


# ---- 4. power plan: parsing, scheme, backups, verified restore ----------------------------------
ENGLISH = """
  Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (Balanced)
  Subgroup GUID: 54533251-82be-4824-96c1-47b60b740d00  (Processor power management)
    Power Setting GUID: 75b0ae3f-bce0-45a7-8c89-c9611c25e100  (Maximum processor frequency)
    Minimum Possible Setting: 0x00000000
    Maximum Possible Setting: 0xffffffff
    Possible Settings increment: 0x00000001
    Possible Settings units: MHz
    Current AC Power Setting Index: 0x00001068
    Current DC Power Setting Index: 0x00000000
"""
FRENCH = ENGLISH.replace("Current AC Power Setting Index", "Index du paramètre d'alimentation secteur actuel") \
    .replace("Current DC Power Setting Index", "Index du paramètre d'alimentation sur batterie actuel") \
    .replace("Minimum Possible Setting", "Paramètre minimum possible")


class PowerPlanParsing(unittest.TestCase):
    def query(self, out, rc=0):
        with mock.patch.object(C.system_tools, "run_system_tool", return_value=SimpleNamespace(returncode=rc, stdout=out)):
            return C.Controller._query_ac_dc("PROCFREQMAX", GUID)

    def test_values_are_read_whatever_the_language(self):
        self.assertEqual(self.query(ENGLISH), (0x1068, 0))
        self.assertEqual(self.query(FRENCH), (0x1068, 0))

    def test_garbage_or_failure_is_unreadable_never_zero(self):
        self.assertIsNone(self.query("nothing useful here"))
        self.assertIsNone(self.query(ENGLISH, rc=1))
        self.assertIsNone(self.query("  Current AC Power Setting Index: 0x00000001"))   # only one value

    def test_active_scheme_guid_is_parsed(self):
        out = "Power Scheme GUID: 381B4222-F694-41F0-9685-FF5BB260DF2E  (Balanced)"
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=SimpleNamespace(returncode=0, stdout=out)):
            self.assertEqual(C.Controller._active_scheme(), GUID)
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=SimpleNamespace(returncode=0, stdout="x")):
            self.assertIsNone(C.Controller._active_scheme())

    def test_writes_go_to_the_named_scheme_and_activate_only_the_active_one(self):
        calls = []

        def fake(exe, args, timeout=0):
            calls.append(list(args))
            return SimpleNamespace(returncode=0, stdout="")
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", fake), \
                mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.assertTrue(C.Controller._set_procfreqmax(3000, 3000, GUID))
            self.assertEqual([a[1] for a in calls], [GUID, GUID, GUID])
            self.assertEqual(calls[-1][0], "/setactive")
            calls.clear()
            self.assertTrue(C.Controller._set_procfreqmax(0, 4000, OTHER))      # not the active scheme
            self.assertEqual([a[1] for a in calls], [OTHER, OTHER])
            self.assertNotIn("/setactive", [a[0] for a in calls])
            calls.clear()
            self.assertTrue(C.Controller._set_procthrottlemax_ac(99, GUID))
            self.assertEqual([a[0] for a in calls], ["/setacvalueindex", "/setactive"])

    def test_a_failed_powercfg_write_reports_failure(self):
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=SimpleNamespace(returncode=1, stdout="")), \
                mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.assertFalse(C.Controller._set_procfreqmax(1, 2, GUID))
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=None):
            self.assertFalse(C.Controller._set_procthrottlemax_ac(99, GUID))


class CapBackup(Tmp):
    def test_backup_holds_the_scheme_and_restore_goes_to_it(self):
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._cap_apply(3000)
            with open(self.cap_file(), encoding="utf-8") as f:
                self.assertEqual(f.read(), f"0,4000,{GUID}")
            self.c._cap_clear()
        self.assertEqual(C.Controller.dry_calls, [(3000, 3000), (0, 4000)])
        self.assertEqual(C.Controller.dry_scheme_calls, [GUID, GUID])
        self.assertFalse(os.path.exists(self.cap_file()))
        self.assertEqual(self.c._cap_now, 0)

    def test_old_backup_file_with_only_numbers_is_still_restored(self):
        with open(self.cap_file(), "w", encoding="utf-8") as f:
            f.write("0,4000")
        self.c._recover_cpu_cap()
        self.assertEqual(C.Controller.dry_calls, [(0, 4000)])
        self.assertEqual(C.Controller.dry_scheme_calls, [None])
        self.assertFalse(os.path.exists(self.cap_file()))

    def test_an_existing_backup_is_never_overwritten_by_values_read_under_a_cap(self):
        with open(self.cap_file(), "w", encoding="utf-8") as f:
            f.write(f"100,200,{GUID}")
        with mock.patch.object(C.Controller, "_procfreqmax", static(lambda scheme=None: (3000, 3000))):
            self.c._cap_apply(3000)
        self.assertEqual(self.c._cpu_cap_saved, (100, 200))
        with open(self.cap_file(), encoding="utf-8") as f:
            self.assertEqual(f.read(), f"100,200,{GUID}")
        self.c._cap_clear()
        self.assertEqual(C.Controller.dry_calls[-1], (100, 200))

    def test_an_unreadable_power_plan_means_no_cap_and_no_made_up_original(self):
        with mock.patch.object(C.Controller, "_procfreqmax", static(lambda scheme=None: None)):
            self.c._cap_apply(3000)
        self.assertIsNone(self.c._cpu_cap_saved)
        self.assertEqual(C.Controller.dry_calls, [])
        self.assertFalse(os.path.exists(self.cap_file()))
        self.assertEqual(self.c._cap_now, 0)

    def test_unreadable_scheme_outside_dry_run_means_no_cap(self):
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.Controller, "_active_scheme", static(lambda: None)), \
                mock.patch.object(C.Controller, "_procfreqmax", static(lambda scheme=None: (0, 0))):
            self.c._cap_apply(3000)
        self.assertIsNone(self.c._cpu_cap_saved)
        self.assertFalse(os.path.exists(self.cap_file()))

    def test_failed_restore_keeps_the_backup_and_is_retried(self):
        self.c._cap_apply(3000)
        ok = {"v": False}

        def setter(ac, dc, scheme=None):
            C.Controller.dry_calls.append((ac, dc))
            return ok["v"]
        with mock.patch.object(C.Controller, "_set_procfreqmax", static(setter)):
            self.c._cap_clear()
            self.assertTrue(os.path.exists(self.cap_file()))
            self.assertIsNotNone(self.c._cpu_cap_saved)
            self.assertTrue(self.c._cap_clear_pending)
            self.assertEqual(self.c._cap_now, 3000)           # still capped, and says so
            self.c._retry_pending(time.monotonic())            # still failing
            self.assertTrue(os.path.exists(self.cap_file()))
            ok["v"] = True
            self.c._retry_pending(time.monotonic() + C.RETRY_S + 1)
        self.assertFalse(os.path.exists(self.cap_file()))
        self.assertIsNone(self.c._cpu_cap_saved)
        self.assertEqual(self.c._cap_now, 0)
        self.assertFalse(self.c._cap_clear_pending)

    def test_unverified_restore_keeps_the_backup(self):
        self.c._cap_apply(3000)
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.Controller, "_set_procfreqmax", static(lambda a, d, s=None: True)), \
                mock.patch.object(C.Controller, "_procfreqmax", static(lambda scheme=None: (3000, 3000))):
            self.c._cap_clear()
        self.assertTrue(os.path.exists(self.cap_file()))
        self.assertTrue(self.c._cap_clear_pending)


class MaxStateBackup(Tmp):
    def setUp(self):
        super().setUp()
        self.c.game_cpu_max_pct = 100

    def test_backup_holds_the_scheme_and_restore_goes_to_it(self):
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._max_state(True)
            with open(self.pct_file(), encoding="utf-8") as f:
                self.assertEqual(f.read(), f"99,{GUID}")
            self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_scheme_calls, [GUID, GUID])
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertFalse(os.path.exists(self.pct_file()))

    def test_old_backup_file_with_only_a_number_is_still_restored(self):
        C.Controller.dry_pct_value = 100
        with open(self.pct_file(), "w", encoding="utf-8") as f:
            f.write("85")
        self.c._recover_max_state()
        self.assertEqual(C.Controller.dry_pct_value, 85)
        self.assertFalse(os.path.exists(self.pct_file()))

    def test_an_existing_backup_is_kept_when_the_game_value_is_applied_again(self):
        with open(self.pct_file(), "w", encoding="utf-8") as f:
            f.write("70")
        C.Controller.dry_pct_value = 100          # what a crashed run left behind
        self.c._max_state(True)
        self.assertEqual(self.c._pct_saved, 70)
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_value, 70)

    def test_failed_or_unverified_restore_is_retried_and_keeps_the_file(self):
        self.c._max_state(True)
        real_set = C.Controller._set_procthrottlemax_ac
        with mock.patch.object(C.Controller, "_set_procthrottlemax_ac", static(lambda pct, scheme=None: False)):
            self.c._max_state(False)
        self.assertTrue(os.path.exists(self.pct_file()))
        self.assertTrue(self.c._pct_restore_pending)
        self.assertEqual(self.c._pct_now, 100)
        self.assertIsNotNone(real_set)
        self.c._retry_pending(time.monotonic())
        self.assertFalse(os.path.exists(self.pct_file()))
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertFalse(self.c._pct_restore_pending)

    def test_unreadable_value_is_never_saved_as_the_original(self):
        with mock.patch.object(C.Controller, "_procthrottlemax_ac", static(lambda scheme=None: None)):
            self.c._max_state(True)
        self.assertIsNone(self.c._pct_saved)
        self.assertEqual(C.Controller.dry_pct_calls, [])


# ---- 5. Performance mode retries -------------------------------------------------------------
class FlakyMode(FakeBios):
    def __init__(self):
        super().__init__()
        self.fail_mode = 0

    def set_hp_mode(self, perf):
        if self.fail_mode > 0:
            self.fail_mode -= 1
            raise RuntimeError("wmi busy")
        super().set_hp_mode(perf)


class PerfRetry(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.c.bios = FlakyMode()

    def test_a_failed_switch_off_is_not_reasserted_and_is_retried(self):
        c = self.c
        c._set_perf(True)
        self.assertTrue(c._perf_on)
        c.bios.fail_mode = 1
        c._set_perf(False)
        self.assertFalse(c._perf_on, "the keep-alive would re-assert Performance mode")
        self.assertTrue(c._perf_pending)
        c.bios.calls.clear()
        c._apply((30, 30))                                    # keep-alive: sends the mode we want
        self.assertIn(("mode", False), c.bios.calls)
        self.assertNotIn(("mode", True), c.bios.calls)
        c._perf_pending = True
        c._retry_pending(time.monotonic())
        self.assertFalse(c._perf_pending)
        self.assertEqual(c.bios.calls.count(("mode", False)), 2)

    def test_a_failed_switch_on_is_retried(self):
        c = self.c
        c.bios.fail_mode = 1
        c._set_perf(True)
        self.assertFalse(c._perf_on)
        self.assertTrue(c._perf_pending)
        c._retry_pending(time.monotonic())
        self.assertTrue(c._perf_on)
        self.assertFalse(c._perf_pending)

    def test_the_end_of_a_game_still_switches_off_after_a_failed_on(self):
        c = self.c
        c._boosting = True
        c.bios.fail_mode = 1
        c._set_perf(True)
        c._end_boost()
        self.assertFalse(c._perf_pending)
        self.assertEqual(c.bios.calls[-1], ("mode", False))


# ---- 6. sensors ----------------------------------------------------------------------------
class FakeSensors:
    """One CPU sample, taken `age` seconds ago, that never gets any fresher."""

    def __init__(self, age, temp=70.0):
        self.t0, self.temp = time.monotonic() - age, temp
        self.watch_gpu = self.gaming = self.economy = False

    def get(self):
        return {"cpu": self.temp, "cpu_t": self.t0, "ppt": 20.0, "gpu": None, "gpu_t": time.monotonic(),
                "cpu_source": "AMD"}

    def stop(self):
        pass


class SensorStaleness(unittest.TestCase):
    def tick(self, c, age=None):
        if age is not None:
            c.sensors = FakeSensors(age)
        c._battery_reader = None
        c._tick()
        return c.snapshot()

    def test_a_fresh_sample_is_used_and_controls_the_fans(self):
        c = make()
        st = self.tick(c, 1.0)
        self.assertIsNotNone(st["target"])
        self.assertIsNotNone(st["ctrl_cpu"])

    def test_a_stale_sample_hands_back_at_once_not_a_timeout_later(self):
        c = make()
        st = self.tick(c, C.SENSOR_STALE_S - 0.5)
        self.assertIsNotNone(st["target"])
        time.sleep(0.8)                                       # the same sample is now older than the limit
        st = self.tick(c)
        self.assertIsNone(st["cpu"])
        self.assertIsNone(st["target"], "fans still controlled although the sample is stale")
        self.assertIsNone(st["ctrl_cpu"], "governor/heat guard would act on a frozen temperature")
        self.assertIsNone(c._ema_cpu)

    def test_the_sensor_alert_is_told_we_would_be_controlling(self):
        c = make()
        seen = []
        real = c.alerter.check
        c.alerter.check = lambda **kw: (seen.append(kw), real(**kw))[1]
        self.tick(c, C.SENSOR_STALE_S + 0.5)
        self.assertTrue(seen[-1]["controlling"])
        self.assertIsNone(seen[-1]["cpu"])
        c2 = make(mode="bios")
        c2.alerter.check = lambda **kw: (seen.append(kw), [])[1]
        self.tick(c2, C.SENSOR_STALE_S + 0.5)
        self.assertFalse(seen[-1]["controlling"])


# ---- 7. cooldown initial values ----------------------------------------------------------------
class Cooldowns(unittest.TestCase):
    def test_first_keepalive_is_not_suppressed_just_after_boot(self):
        c = make()
        self.assertEqual(c._last_keepalive, -1e9)
        self.assertEqual(c._last_unlock_t, -1e9)
        self.assertEqual(c._last_write_t, -1e9)
        with mock.patch.object(C.time, "monotonic", return_value=5.0):     # a PC that booted 5 s ago
            c._apply((30, 30))
        self.assertEqual(c.bios.kinds(), ["mode", "levels"])

    def test_resume_resets_the_unlock_cooldown(self):
        c = make()
        c._last_unlock_t = 123.0
        c._on_resume(100)
        self.assertEqual(c._last_unlock_t, -1e9)


# ---- 8. profile switches ---------------------------------------------------------------------------
def prof(**kw):
    base = {"fan": "target", "target_c": 75, "perf": True, "cpu_cap_mhz": 4000, "ab": False, "ab_profile": 3,
            "governor": True, "limit_c": 85, "floor_mhz": 3000, "cpu_max_pct": 0}
    base.update(kw)
    return base


class ProfileSwitch(Tmp):
    def setUp(self):
        super().setUp()
        c = self.c
        c.profiles = GP.clean_all({"a.exe": prof(name="A"), "b.exe": prof(name="B", fan="auto", target_c=70),
                                   "c.exe": prof(name="C", cpu_cap_mhz=3500),
                                   "d.exe": prof(name="D", limit_c=80, floor_mhz=2800),
                                   "e.exe": prof(name="E", perf=False), "f.exe": prof(name="F", ab=True)})
        c._boosting, c._game = True, "a.exe"
        self.go("a.exe")
        c._cpu_cap(True)
        c._set_perf(True)
        c.bios.calls.clear()
        C.Controller.dry_calls.clear()
        self.ab = []
        c._afterburner = lambda start: self.ab.append(start)

    def go(self, exe):
        self.c.games.last_names = {exe}
        self.c._game = exe
        key, p = self.c._resolve_profile()
        self.c._profile_key, self.c._profile = key, p
        return key, p

    def switch(self, exe):
        self.c.games.last_names = {exe}
        self.c._game = exe
        key, p = self.c._resolve_profile()
        self.c._switch_profile(key, p)

    def test_only_fan_settings_changed_touches_nothing_else(self):
        self.c._gov.cap = 3700                      # the governor had lowered the cap
        self.switch("b.exe")
        self.assertEqual(C.Controller.dry_calls, [], "the CPU cap was toggled for a fan-only change")
        self.assertEqual(self.c._gov.cap, 3700, "governor state was reset")
        self.assertNotIn("mode", self.c.bios.kinds())
        self.assertEqual(self.ab, [])

    def test_a_different_cap_goes_straight_to_the_new_value(self):
        self.switch("c.exe")
        self.assertEqual(C.Controller.dry_calls, [(3500, 3500)])      # no restore of the original in between
        self.assertEqual(self.c._gov.ceiling, 3500)

    def test_governor_inputs_are_updated_in_place(self):
        self.c._gov.cap = 3700
        self.switch("d.exe")
        self.assertEqual(C.Controller.dry_calls, [])
        self.assertEqual((self.c._gov.limit_c, self.c._gov.floor), (80.0, 2800))
        self.assertEqual(self.c._gov.cap, 3700)

    def test_performance_mode_only_when_it_changes(self):
        self.switch("e.exe")
        self.assertEqual(self.c.bios.calls, [("mode", False)])

    def test_afterburner_only_when_it_changes(self):
        self.switch("f.exe")
        self.assertEqual(self.ab, [True])

    def test_the_profiles_command_with_nothing_changed_does_nothing(self):
        self.c.send("profiles", {k: dict(v) for k, v in self.c.profiles.items()})
        self.c._drain_commands()
        self.assertEqual(C.Controller.dry_calls, [])
        self.assertEqual(self.c.bios.calls, [])


# ---- 9. dynamic refresh ------------------------------------------------------------------------
class DynamicRefresh(unittest.TestCase):
    def setUp(self):
        self.saved = (display.internal_display, display.get_refresh, display.max_refresh, display.set_refresh,
                      drr.state, drr.set_dynamic, C.DRR_SETTLE_S)
        display.internal_display = lambda: object()
        display.get_refresh = lambda dev: 144
        display.max_refresh = lambda dev: 144
        display.set_refresh = lambda dev, hz: True
        C.DRR_SETTLE_S = 0
        self.c = make(battery_mode=True)
        self.c._on_batt = True

    def tearDown(self):
        (display.internal_display, display.get_refresh, display.max_refresh, display.set_refresh,
         drr.state, drr.set_dynamic, C.DRR_SETTLE_S) = self.saved

    def run_with(self, rc, states):
        states = list(states)
        drr.set_dynamic = lambda *a, **k: rc
        drr.state = lambda: states.pop(0) if len(states) > 1 else states[0]
        self.c._apply_refresh()

    def test_a_failed_call_is_not_remembered_as_unsupported(self):
        self.run_with(-1, [None])
        self.assertFalse(self.c._drr_unsupported)
        self.assertFalse(os.path.exists(self.c._drr_flag))

    def test_an_unreadable_state_is_not_remembered_as_unsupported(self):
        self.run_with(0, [None])
        self.assertFalse(self.c._drr_unsupported)

    def test_accepted_but_never_dynamic_is_remembered(self):
        self.run_with(0, [{"dynamic": False}])
        self.assertTrue(self.c._drr_unsupported)
        self.assertTrue(os.path.exists(self.c._drr_flag))

    def test_a_slow_change_is_seen_after_the_short_wait(self):
        self.run_with(0, [{"dynamic": False}, {"dynamic": True}])
        self.assertFalse(self.c._drr_unsupported)
        self.assertEqual(self.c.drr_status, "on")


# ---- 3. the independent watchdog --------------------------------------------------------------------
class WatchdogUnit(unittest.TestCase):
    def setUp(self):
        self.saved = C.HpBios
        self.wbios = FakeBios()
        C.HpBios = lambda: self.wbios
        self.c = make()
        self.c._publish(ready=True, target=(30, 30), mt=time.monotonic() - 100)
        self.c._last_written = (30, 30)
        self.wd = C.FanWatchdog(self.c)

    def tearDown(self):
        C.HpBios = self.saved

    def test_a_silent_loop_gets_the_fans_released_once(self):
        b = self.wd.check()
        self.assertEqual(self.wbios.calls, [("release",)])
        self.assertIsNone(self.c._last_written)               # the loop re-asserts when it wakes up
        self.wd.check(b)
        self.assertEqual(self.wbios.calls, [("release",)], "released again for the same stall")
        self.c._publish(mt=time.monotonic() - 50)             # it came back, then stalled again
        self.wd.check(b)
        self.assertEqual(self.wbios.calls.count(("release",)), 2)

    def test_a_healthy_loop_is_left_alone(self):
        self.c._publish(mt=time.monotonic())
        self.wd.check()
        self.assertEqual(self.wbios.calls, [])

    def test_nothing_is_done_when_the_fans_are_not_ours(self):
        self.c._publish(target=None)
        self.wd.check()
        self.c._publish(target=(30, 30), ready=False)
        self.wd.check()
        self.assertEqual(self.wbios.calls, [])

    def test_a_failed_release_is_retried(self):
        self.wbios.fail_release = True
        b = self.wd.check()
        self.assertIsNone(b)
        self.wbios.fail_release = False
        self.wd.check(b)
        self.assertEqual(self.wbios.calls, [("release",)])

    def test_it_stays_quiet_while_the_controller_is_stopping(self):
        self.c._stop_evt.set()
        self.wd.check()
        self.assertEqual(self.wbios.calls, [])


class WatchdogLive(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved_wd = (C.WATCHDOG_POLL_S, C.WATCHDOG_STALL_S)
        C.WATCHDOG_POLL_S, C.WATCHDOG_STALL_S = 0.05, 0.4

    def tearDown(self):
        C.WATCHDOG_POLL_S, C.WATCHDOG_STALL_S = self.saved_wd
        super().tearDown()

    def test_a_hung_loop_is_rescued_and_then_recovers(self):
        c = self.start()
        self.wait(lambda: not self.bios.released and self.bios.levels[0] >= 20, "never took control")
        gate = threading.Event()
        real = c._tick
        c._tick = lambda: (gate.wait(5), real())[1]            # the loop hangs inside a tick
        self.wait(lambda: self.bios.released, "the watchdog did not hand the fans back")
        self.assertEqual(c._wd.releases, 1)
        gate.set()
        c._tick = real
        self.wait(lambda: not self.bios.released, "the loop did not re-assert its levels after recovering")
        self.stop()
        self.assertFalse(c._wd.is_alive(), "watchdog thread outlived the controller")

    def test_the_watchdog_starts_and_stops_with_the_controller(self):
        c = self.start()
        self.assertTrue(c._wd.is_alive())
        self.stop()
        self.assertFalse(c._wd.is_alive())


# ---- 10. shutdown --------------------------------------------------------------------------------
class FlakyRelease(FakeBios):
    def __init__(self, fails):
        super().__init__()
        self.fails = fails

    def release_to_bios(self):
        if self.fails > 0:
            self.fails -= 1
            self.calls.append(("release-failed",))
            raise RuntimeError("wmi busy")
        super().release_to_bios()


class Shutdown(Tmp):
    def prepare(self, bios):
        c = self.c
        c.bios = bios
        c.sensors = FakeSensors(0)
        c._perf_on = True
        c._we_set_max = True
        c._cap_apply(3000)
        return c

    def test_fans_are_released_before_anything_else(self):
        c = self.prepare(FakeBios())
        order = []
        c.bios.set_hp_mode = lambda p: order.append(("mode", p))
        c.bios.release_to_bios = lambda: order.append(("release",))
        c.bios.set_max_fan = lambda on: order.append(("maxfan", on))
        c._shutdown()
        self.assertEqual(order[0], ("release",))
        self.assertIn(("mode", False), order)
        self.assertIn(("maxfan", False), order)
        self.assertEqual(C.Controller.dry_calls[-1], (0, 4000))

    def test_a_failing_release_is_retried_before_the_rest(self):
        c = self.prepare(FlakyRelease(2))
        c._shutdown()
        kinds = c.bios.kinds()
        self.assertEqual(kinds[:3], ["release-failed", "release-failed", "release"])
        self.assertIn(("mode", False), c.bios.calls)

    def test_a_dead_bios_does_not_stop_the_rest_of_the_cleanup(self):
        c = self.prepare(FlakyRelease(99))
        c._shutdown()
        self.assertEqual(c.bios.kinds().count("release-failed"), 3)
        self.assertEqual(C.Controller.dry_calls[-1], (0, 4000), "CPU cap left behind")


if __name__ == "__main__":
    unittest.main()
