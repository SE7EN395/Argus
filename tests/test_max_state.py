"""Maximum processor state (%) while gaming: AC only, saved and restored, crash-safe.
Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import game_profiles as GP                      # noqa: E402
from sample_profiles import SAMPLE, sample    # noqa: E402
from argus import settings_check as SC                     # noqa: E402
from test_controller import make                # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402


def reset(value=99):
    C.Controller.dry_pct_calls.clear()
    C.Controller.dry_calls.clear()
    C.Controller.dry_pct_value = value


# ---- data / validation ------------------------------------------------------------
class MaxStateData(unittest.TestCase):
    def test_profile_field_defaults_to_full_boost_and_is_validated(self):
        self.assertEqual(GP.clean({})["cpu_max_pct"], 100)
        self.assertEqual(GP.clean({"cpu_max_pct": 0})["cpu_max_pct"], 0)          # 0 = leave alone
        self.assertEqual(GP.clean({"cpu_max_pct": 99})["cpu_max_pct"], 99)
        self.assertEqual(GP.clean({"cpu_max_pct": 7})["cpu_max_pct"], 50)         # clamped
        self.assertEqual(GP.clean({"cpu_max_pct": 900})["cpu_max_pct"], 100)
        self.assertEqual(GP.clean({"cpu_max_pct": "x"})["cpu_max_pct"], 100)      # junk -> default
        self.assertEqual(GP.clean({"cpu_max_pct": True})["cpu_max_pct"], 100)     # bool is not a number

    def test_shipped_profiles_carry_the_field(self):
        for prof in SAMPLE.values():
            self.assertEqual(prof["cpu_max_pct"], 100)

    def test_global_setting_is_validated(self):
        defaults = {"game_cpu_max_pct": 100}
        for bad in ("x", -5, 20, 101, None, True):
            s, changed = SC.sanitize({"game_cpu_max_pct": bad}, defaults, 5500, ())
            self.assertEqual(s["game_cpu_max_pct"], 100, bad)
        for good in (0, 50, 99, 100):
            s, changed = SC.sanitize({"game_cpu_max_pct": good}, defaults, 5500, ())
            self.assertEqual(s["game_cpu_max_pct"], good)
            self.assertNotIn("game_cpu_max_pct", changed)


# ---- the methods, directly -----------------------------------------------------
class MaxStateMethods(unittest.TestCase):
    def setUp(self):
        reset(99)
        self.dir = tempfile.TemporaryDirectory()
        self.c = make(game_cpu_max_pct=100)
        self.c._state_path = os.path.join(self.dir.name, "lowered_refresh.txt")

    def tearDown(self):
        self.dir.cleanup()

    def backup(self):
        return os.path.join(self.dir.name, "max_state_restore.txt")

    def test_apply_saves_your_value_then_restore_puts_it_back(self):
        self.c._max_state(True)
        self.assertEqual(C.Controller.dry_pct_calls, [100])
        with open(self.backup(), encoding="utf-8") as f:
            self.assertEqual(f.read(), "99")
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_calls, [100, 99])
        self.assertFalse(os.path.exists(self.backup()))
        self.assertEqual(C.Controller.dry_pct_value, 99)

    def test_nothing_is_written_when_the_value_already_matches(self):
        reset(100)
        self.c._max_state(True)
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_calls, [])
        self.assertFalse(os.path.exists(self.backup()))

    def test_zero_means_leave_it_alone(self):
        self.c.game_cpu_max_pct = 0
        self.c._max_state(True)
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_calls, [])

    def test_applying_twice_keeps_the_original_value(self):
        self.c._max_state(True)
        self.c._max_state(True)
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_value, 99)        # not 100: the first save was kept

    def test_restore_without_apply_does_nothing(self):
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_pct_calls, [])

    def test_crash_recovery_restores_the_value_left_behind(self):
        self.c._max_state(True)                                  # "crash": never restored
        self.assertEqual(C.Controller.dry_pct_value, 100)
        fresh = make(game_cpu_max_pct=100)
        fresh._state_path = self.c._state_path                   # next start finds the backup file
        fresh._recover_max_state()
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertFalse(os.path.exists(self.backup()))

    def test_recovery_with_no_backup_does_nothing(self):
        self.c._recover_max_state()
        self.assertEqual(C.Controller.dry_pct_calls, [])

    def test_only_the_ac_value_is_ever_written(self):
        # the setter takes one number (and the scheme to write it to): there is no DC argument to get wrong
        import inspect
        self.assertEqual(list(inspect.signature(C.Controller._set_procthrottlemax_ac).parameters), ["pct", "scheme"])


# ---- inside the real controller thread -----------------------------------------
def boosting_settings(**kw):
    return dict(game_profiles=sample(), **kw)


class MaxStateInGames(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        reset(99)

    def test_game_start_sets_100_and_game_end_restores_your_value(self):
        c = self.start(game_profiles=sample(), game_cpu_max_pct=0)
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: C.Controller.dry_pct_calls[:1] == [100], "Max state was not raised for the game")
        # the state is published at the end of the same tick that wrote the value: wait for it, don't race it
        self.wait(lambda: c.snapshot().get("boosting"), "boost not published")
        self.found = None
        self.wait(lambda: C.Controller.dry_pct_calls[-1:] == [99], "Max state was not restored", timeout=40)
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.stop()

    def test_a_profile_can_opt_out(self):
        profs = sample()
        profs["alpha.exe"]["cpu_max_pct"] = 0
        c = self.start(game_profiles=profs, game_cpu_max_pct=100)     # global says 100, the profile says no
        c.games.last_names = {"alpha.exe"}
        self.found = "alpha.exe"
        self.wait(lambda: c.snapshot().get("boosting") and c.snapshot().get("profile") == "Alpha Game", "no Alpha profile")
        time.sleep(0.4)
        self.assertEqual(C.Controller.dry_pct_calls, [], "Max state changed although the profile opted out")
        self.stop()

    def test_game_without_a_profile_uses_the_global_setting(self):
        c = self.start(game_profiles={}, game_cpu_max_pct=100)
        self.found = "somegame.exe"
        self.wait(lambda: C.Controller.dry_pct_calls[:1] == [100], "global Max state not applied")
        self.stop()
        self.assertEqual(C.Controller.dry_pct_value, 99, "app exit did not restore your value")

    def test_turning_the_global_setting_off_mid_game_restores_at_once(self):
        c = self.start(game_profiles={}, game_cpu_max_pct=100)
        self.found = "somegame.exe"
        self.wait(lambda: C.Controller.dry_pct_value == 100, "not applied")
        c.send("game_cpu_max_pct", 0)
        self.wait(lambda: C.Controller.dry_pct_value == 99, "not restored after switching it off")
        self.stop()

    def test_profile_switch_does_not_lose_your_original_value(self):
        c = self.start(game_profiles=sample(), game_cpu_max_pct=100)
        c.games.last_names = {"anticheat.helper.exe"}
        self.found = "EAAntiCheat.GameServiceLauncher.exe"
        self.wait(lambda: C.Controller.dry_pct_value == 100, "not applied")
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("profile") == "Beta Game", "profile did not switch")
        self.found = None
        self.wait(lambda: C.Controller.dry_pct_value == 99, "original value lost after a profile switch", timeout=40)
        self.stop()


if __name__ == "__main__":
    unittest.main()
