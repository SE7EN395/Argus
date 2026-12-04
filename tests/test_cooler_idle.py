"""Cooler idle: Maximum processor state held at idle_max_pct (AC only) outside games, on top of the existing
saved-original / backup / verify / retry machinery. Run: python -m unittest discover -s tests
"""
import inspect
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan

from argus import controller as C                          # noqa: E402
from argus import settings_check as SC                     # noqa: E402
from test_controller import make                # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402


def reset(value=100):
    C.Controller.dry_pct_calls.clear()
    C.Controller.dry_calls.clear()
    C.Controller.dry_pct_value = value


def cmd(c, on, pct=99):
    c._cmds.put(("cooler_idle", {"cooler_idle": on, "idle_max_pct": pct}))
    c._drain_commands()


class Base(unittest.TestCase):
    def setUp(self):
        reset(100)
        self.dir = tempfile.TemporaryDirectory()
        self.c = make(cooler_idle=True, idle_max_pct=99, game_cpu_max_pct=100)
        self.c._state_path = os.path.join(self.dir.name, "state.txt")
        self.backup = os.path.join(self.dir.name, "max_state_restore.txt")

    def tearDown(self):
        self.dir.cleanup()

    def calls(self):
        return list(C.Controller.dry_pct_calls)

    def game_start(self):
        self.c._boosting = True
        self.c._req_max_state(True)

    def game_end(self):
        self.c._boosting = False
        self.c._req_max_state(False)


class Wish(Base):
    def test_idle_wish_is_applied_with_the_original_saved_once(self):
        self.c._req_max_state(False)
        self.assertEqual(self.calls(), [99])
        self.assertEqual(self.c._pct_saved, 100)
        with open(self.backup, encoding="utf-8") as f:
            self.assertEqual(f.read(), "100")                       # unchanged backup format
        self.assertTrue(self.c._cooler_holding())

    def test_default_is_off_and_nothing_is_written(self):
        c = make()
        c._state_path = self.c._state_path
        self.assertFalse(c.cooler_idle)
        self.assertEqual(c.idle_max_pct, 99)
        c._req_max_state(False)
        self.assertEqual(self.calls(), [])
        self.assertFalse(c._cooler_holding())

    def test_a_value_that_already_equals_the_wish_is_not_written_or_restored(self):          # (a)
        reset(99)
        self.c._req_max_state(False)
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.c._pct_saved)
        self.assertFalse(os.path.exists(self.backup))
        self.assertTrue(self.c._cooler_holding())
        cmd(self.c, False)
        self.assertEqual(self.calls(), [])
        self.assertEqual(C.Controller.dry_pct_value, 99)           # still the user's own value
        self.assertFalse(self.c._cooler_holding())

    def test_game_start_writes_the_game_value_and_game_end_goes_back_to_idle_not_the_original(self):   # (b)
        self.c._req_max_state(False)
        self.game_start()
        self.assertEqual(self.calls(), [99, 100])
        self.assertEqual(self.c._pct_saved, 100)                   # saved once, at the first change
        self.assertFalse(self.c._cooler_holding())
        self.game_end()
        self.assertEqual(self.calls(), [99, 100, 99])
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertEqual(self.c._pct_saved, 100)
        self.assertTrue(self.c._cooler_holding())
        with open(self.backup, encoding="utf-8") as f:
            self.assertEqual(f.read(), "100")

    def test_turning_it_off_restores_the_original(self):                                      # (c)
        self.c._req_max_state(False)
        cmd(self.c, False)
        self.assertEqual(self.calls(), [99, 100])
        self.assertEqual(C.Controller.dry_pct_value, 100)
        self.assertIsNone(self.c._pct_saved)
        self.assertFalse(os.path.exists(self.backup))
        self.assertFalse(self.c._cooler_holding())

    def test_turning_it_on_idle_applies_at_once(self):
        c = make(game_cpu_max_pct=100)
        c._state_path = self.c._state_path
        cmd(c, True)
        self.assertEqual(self.calls(), [99])
        cmd(c, True, 80)                                           # a new value follows
        self.assertEqual(self.calls(), [99, 80])
        self.assertEqual(c._pct_saved, 100)

    def test_turned_on_mid_game_is_applied_after_the_game(self):                              # (d)
        c = make(game_cpu_max_pct=100)
        c._state_path = self.c._state_path
        reset(80)
        c._boosting = True
        c._req_max_state(True)
        self.assertEqual(self.calls(), [100])
        cmd(c, True)
        self.assertEqual(self.calls(), [100])                      # the game keeps its value
        c._boosting = False
        c._req_max_state(False)
        self.assertEqual(self.calls(), [100, 99])
        self.assertEqual(c._pct_saved, 80)
        cmd(c, False)
        self.assertEqual(C.Controller.dry_pct_value, 80)

    def test_turned_off_mid_game_changes_nothing_until_the_game_ends(self):
        self.c._req_max_state(False)
        self.game_start()
        cmd(self.c, False)
        self.assertEqual(self.calls(), [99, 100])
        self.game_end()
        self.assertEqual(self.calls(), [99, 100, 100])             # original (100) comes back
        self.assertIsNone(self.c._pct_saved)

    def test_a_game_that_leaves_max_state_alone_gets_the_users_value_not_the_idle_one(self):
        self.c.game_cpu_max_pct = 0
        self.c._req_max_state(False)
        self.game_start()
        self.assertEqual(self.calls(), [99, 100])                  # restored to the original for the game
        self.game_end()
        self.assertEqual(self.calls(), [99, 100, 99])

    def test_value_is_clamped_to_50_99(self):
        self.assertEqual(C.Controller._clean_idle_pct(100), 99)
        self.assertEqual(C.Controller._clean_idle_pct(10), 50)
        self.assertEqual(C.Controller._clean_idle_pct("x"), 99)
        self.assertEqual(C.Controller._clean_idle_pct(True), 99)
        self.assertEqual(C.Controller._clean_idle_pct(None), 99)
        c = make(cooler_idle=True, idle_max_pct=100)
        self.assertEqual(c.idle_max_pct, 99)
        cmd(c, True, 100)
        self.assertEqual(c.idle_max_pct, 99)

    def test_heat_guard_and_governor_use_procfreqmax_only(self):                               # (h)
        self.c._req_max_state(False)
        before = self.calls()
        self.c._req_cap(3000, "by the heat guard")
        self.assertEqual(C.Controller.dry_calls[-1], (3000, 3000))
        self.c._req_cap(0)
        self.assertEqual(self.calls(), before)                      # Max processor state untouched
        self.assertTrue(self.c._cooler_holding())


class Restore(Base):
    def test_restore_everything_restores_and_keeps_cooler_idle_off_until_toggled(self):        # (f)
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.c._restore_all()
        self.assertEqual(C.Controller.dry_pct_value, 100)
        self.assertIsNone(self.c._pct_saved)
        self.assertFalse(os.path.exists(self.backup))
        self.assertTrue(self.c.cooler_idle)                         # the saved setting is untouched
        self.assertTrue(self.c._cooler_suppressed)
        self.assertFalse(self.c._cooler_holding())
        n = len(self.calls())
        self.game_start()
        self.game_end()
        self.assertEqual(C.Controller.dry_pct_value, 100)           # game value, then back to the user's own
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_pct_value, 100)
        cmd(self.c, True, 90)                                       # same on/off state: still suppressed
        self.assertEqual(C.Controller.dry_pct_value, 100)
        cmd(self.c, False)                                          # the user toggles it off ...
        cmd(self.c, True)                                           # ... and on again
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertTrue(self.c._cooler_holding())
        self.assertGreater(len(self.calls()), n)

    def test_shutdown_restores_the_original_even_though_cooler_idle_is_on(self):
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.c._shutdown()
        self.assertEqual(C.Controller.dry_pct_value, 100)
        self.assertIsNone(self.c._pct_saved)
        self.assertFalse(os.path.exists(self.backup))

    def test_crash_recovery_is_unchanged(self):                                                # (g)
        self.c._req_max_state(False)                                # "crash" while idle holds 99
        fresh = make(cooler_idle=True)
        fresh._state_path = self.c._state_path
        fresh._recover_max_state()
        self.assertEqual(C.Controller.dry_pct_value, 100)
        self.assertFalse(os.path.exists(self.backup))

    def test_failed_idle_apply_is_asked_for_again_at_most_once_a_minute(self):
        c = self.c
        orig = inspect.getattr_static(C.Controller, "_set_procthrottlemax_ac")
        C.Controller._set_procthrottlemax_ac = staticmethod(lambda pct, scheme=None: False)
        try:
            c._req_max_state(False)
        finally:
            C.Controller._set_procthrottlemax_ac = orig
        self.assertIsNone(c._pct_now)
        t = time.monotonic()
        c._retry_pending(t)
        self.assertEqual(C.Controller.dry_pct_value, 99)            # the retry worked
        self.assertEqual(c._pct_now, 99)
        n = len(self.calls())
        c._retry_pending(t + 1)                                     # holding: nothing more
        self.assertEqual(len(self.calls()), n)

    def test_retry_not_hammering_when_the_plan_stays_unreadable(self):
        c = self.c
        asked = []
        c._req_max_state = lambda on: asked.append(on)
        c._pct_now = None
        t = time.monotonic()
        c._retry_pending(t)
        c._retry_pending(t + 30)
        c._retry_pending(t + 61)
        self.assertEqual(asked, [False, False])


class BatteryAndSettings(unittest.TestCase):
    def test_only_the_ac_value_is_ever_written(self):                                         # (e)
        seen = []

        class R:
            returncode = 0
            stdout = ""

        def fake_run(exe, args, *a, **k):
            seen.append(list(args))
            return R()
        saved = (C.system_tools.run_system_tool, inspect.getattr_static(C.Controller, "_dry"),
                 inspect.getattr_static(C.Controller, "_active_scheme"))
        C.system_tools.run_system_tool = fake_run
        C.Controller._dry = staticmethod(lambda: False)
        C.Controller._active_scheme = staticmethod(lambda: None)
        try:
            self.assertTrue(C.Controller._set_procthrottlemax_ac(99, None))
        finally:
            C.system_tools.run_system_tool, C.Controller._dry, C.Controller._active_scheme = saved
        flat = " ".join(" ".join(a) for a in seen)
        self.assertIn("/setacvalueindex", flat)
        self.assertNotIn("/setdcvalueindex", flat)

    def test_settings_check_rejects_100_and_junk(self):
        defaults = {"cooler_idle": False, "idle_max_pct": 99}
        for raw, want in ((100, 99), (150, 99), (10, 50), (75, 75), ("x", 99), (None, 99), (True, 99), (float("nan"), 99)):
            s, _ = SC.sanitize({"idle_max_pct": raw}, defaults, 5500, ())
            self.assertEqual(s["idle_max_pct"], want, raw)
        s, changed = SC.sanitize({"cooler_idle": "yes"}, defaults, 5500, ())
        self.assertFalse(s["cooler_idle"])
        self.assertIn("cooler_idle", changed)
        s, changed = SC.sanitize({"cooler_idle": True, "idle_max_pct": 70}, defaults, 5500, ())
        self.assertEqual((s["cooler_idle"], s["idle_max_pct"], changed), (True, 70, []))

    def test_app_defaults_and_switch_are_wired(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        src = ""
        for name in ("app_settings.py", "tab_settings.py"):
            with open(os.path.join(root, "argus", name), encoding="utf-8") as f:
                src += f.read()
        self.assertIn('"cooler_idle": False,', src)
        self.assertIn('"idle_max_pct": 99,', src)
        self.assertIn("Cooler idle: stop the CPU boosting outside games", src)
        self.assertIn('self.ctrl.send("cooler_idle"', src)


class InTheLoop(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        reset(100)

    def test_published_state_and_startup_hold(self):
        c = self.start(cooler_idle=True)
        self.wait(lambda: C.Controller.dry_pct_calls[:1] == [99], "idle value never applied")
        self.wait(lambda: c.snapshot().get("cooler_idle") is True, "state does not say it is holding")
        self.assertFalse(c.snapshot().get("cooler_idle_suppressed"))
        c.send("cooler_idle", {"cooler_idle": False, "idle_max_pct": 99})
        self.wait(lambda: c.snapshot().get("cooler_idle") is False and C.Controller.dry_pct_value == 100,
                  "turning it off did not restore")
        self.stop()
        self.assertEqual(C.Controller.dry_pct_value, 100)

    def test_stop_restores_the_original(self):
        c = self.start(cooler_idle=True)
        self.wait(lambda: C.Controller.dry_pct_value == 99, "idle value never applied")
        self.stop()
        self.assertEqual(C.Controller.dry_pct_value, 100)

    def test_off_by_default_nothing_written(self):
        c = self.start()
        time.sleep(0.4)
        self.assertEqual(C.Controller.dry_pct_calls, [])
        self.assertFalse(c.snapshot().get("cooler_idle"))
        self.stop()

    def test_restore_all_command_suppresses_until_toggled(self):
        c = self.start(cooler_idle=True)
        self.wait(lambda: c.snapshot().get("cooler_idle") is True, "never held")
        c.send("restore_all")
        self.wait(lambda: C.Controller.dry_pct_value == 100 and c.snapshot().get("cooler_idle_suppressed"),
                  "restore_all did not restore and suppress")
        self.assertFalse(c.snapshot().get("cooler_idle"))
        c.send("cooler_idle", {"cooler_idle": False, "idle_max_pct": 99})
        c.send("cooler_idle", {"cooler_idle": True, "idle_max_pct": 99})
        self.wait(lambda: c.snapshot().get("cooler_idle") is True, "toggling did not bring it back")
        self.stop()


if __name__ == "__main__":
    unittest.main()
