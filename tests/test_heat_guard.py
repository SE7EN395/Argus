"""Heat guard: protects the CPU outside games, and hands over cleanly to Game Boost.
Run: python -m unittest discover -s tests
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import game_profiles as GP                      # noqa: E402
from sample_profiles import SAMPLE, sample    # noqa: E402
from argus.governor import HeatGuard                  # noqa: E402
from test_controller_loop import LoopHarness, Sensors   # noqa: E402

ORIGINAL = (0, 4000)          # what the dry-run power plan "had" before any cap


class GuardSteps(unittest.TestCase):
    """The guard's decisions, without a controller."""

    def test_short_burst_does_nothing_then_steps_down_to_the_floor(self):
        g = HeatGuard(92, 2600, 0)
        self.assertIsNone(g.update(95, 0))
        self.assertIsNone(g.update(95, 29))                  # under 30 s: a burst, not a problem
        self.assertEqual(g.update(95, 30), 3600)              # below the ~3.8 GHz everyday clock
        self.assertEqual(g.update(95, 50), 3200)
        self.assertEqual(g.update(95, 70), 2800)
        self.assertEqual(g.update(95, 90), 2600)              # the floor
        self.assertIsNone(g.update(95, 110))                  # never below it

    def test_lets_go_completely_after_cooling(self):
        g = HeatGuard(92, 2600, 0)
        g.update(95, 0)
        g.update(95, 30)                                      # 3600
        self.assertIsNone(g.update(80, 60))                   # cooling starts (10 C under the limit)
        self.assertEqual(g.update(80, 150), 0)                # 3600 + 200 is above the start: cap removed
        self.assertEqual(g.cap, 0)

    def test_cooling_must_last_before_raising(self):
        g = HeatGuard(92, 2600, 0)
        g.update(95, 0)
        g.update(95, 30)
        g.update(80, 60)
        self.assertIsNone(g.update(80, 100))                  # only 40 s cool
        self.assertIsNone(g.update(90, 160))                  # warm again (not 10 C under): timer reset
        self.assertEqual(g.cap, 3600)


class GuardInTheLoop(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        C.Controller.dry_calls.clear()
        C.Controller.dry_pct_calls.clear()
        C.Controller.dry_pct_value = 99
        self.saved_guard = (HeatGuard.SUSTAIN_S, HeatGuard.MIN_INTERVAL_S, HeatGuard.RECOVER_S)
        HeatGuard.SUSTAIN_S, HeatGuard.MIN_INTERVAL_S, HeatGuard.RECOVER_S = 0.3, 0.2, 0.4

    def tearDown(self):
        HeatGuard.SUSTAIN_S, HeatGuard.MIN_INTERVAL_S, HeatGuard.RECOVER_S = self.saved_guard
        super().tearDown()

    def hot_until_capped(self, c, mhz=3600):
        Sensors.temp = 95.0
        self.wait(lambda: c.snapshot().get("guard_mhz") == mhz, f"guard never capped at {mhz}")

    def test_caps_when_hot_with_no_game_and_restores_when_cool(self):
        c = self.start()
        self.hot_until_capped(c)
        self.assertEqual(C.Controller.dry_calls[0], (3600, 3600))
        self.wait(lambda: c.snapshot().get("guard_mhz") == 2600, "never reached the floor")
        Sensors.temp = 50.0
        self.wait(lambda: not c.snapshot().get("guard_mhz"), "never let go after cooling", timeout=10)
        self.assertEqual(C.Controller.dry_calls[-1], ORIGINAL, "your own setting was not restored")
        self.stop()

    def test_alerts_once_when_it_first_steps_in(self):
        c = self.start()
        self.hot_until_capped(c)
        self.wait(lambda: any(a["kind"] == "heat_guard" for a in c.snapshot().get("alerts") or []), "no alert")
        self.stop()

    def test_a_short_burst_is_ignored(self):
        HeatGuard.SUSTAIN_S = 2.0
        c = self.start()
        Sensors.temp = 95.0
        time.sleep(0.6)
        Sensors.temp = 50.0
        time.sleep(0.6)
        self.assertEqual(C.Controller.dry_calls, [])
        self.stop()

    def test_switched_off_does_nothing(self):
        c = self.start(heat_guard=False)
        Sensors.temp = 95.0
        time.sleep(1.0)
        self.assertEqual(C.Controller.dry_calls, [])
        self.assertFalse(c.snapshot().get("guard_mhz"))
        self.stop()

    def test_switching_off_while_it_holds_a_cap_lifts_it(self):
        c = self.start()
        self.hot_until_capped(c)
        c.send("heat_guard", {"heat_guard": False})
        self.wait(lambda: C.Controller.dry_calls[-1] == ORIGINAL, "cap not lifted when switched off")
        time.sleep(0.6)
        self.assertEqual(C.Controller.dry_calls[-1], ORIGINAL, "it capped again while switched off")
        self.stop()

    def test_game_without_a_cap_takes_over_and_lifts_the_guards_cap(self):
        c = self.start(game_profiles={}, game_cpu_cap_mhz=0)
        self.hot_until_capped(c)
        Sensors.temp = 60.0
        self.found = "somegame.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        self.wait(lambda: C.Controller.dry_calls[-1] == ORIGINAL, "the guard's cap stayed on in the game")
        self.assertFalse(c.snapshot().get("guard_mhz"))
        self.stop()

    def test_game_with_its_own_cap_replaces_the_guards_and_the_original_comes_back_at_the_end(self):
        c = self.start(game_profiles=sample())
        self.hot_until_capped(c)
        Sensors.temp = 60.0
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        fc_cap = SAMPLE["beta.exe"]["cpu_cap_mhz"]
        self.wait(lambda: C.Controller.dry_calls[-1] == (fc_cap, fc_cap), "the game's cap was not applied")
        self.assertNotIn(ORIGINAL, C.Controller.dry_calls, "restored in between: the hand-off was not seamless")
        self.found = None
        self.wait(lambda: C.Controller.dry_calls[-1] == ORIGINAL, "original not restored after the game", timeout=10)
        self.stop()

    def test_never_acts_while_a_game_runs(self):
        c = self.start(game_profiles={}, game_cpu_cap_mhz=0, game_governor=False)
        self.found = "somegame.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        Sensors.temp = 95.0
        time.sleep(1.0)
        self.assertEqual(C.Controller.dry_calls, [])
        self.stop()

    def test_app_exit_restores_your_setting(self):
        c = self.start()
        self.hot_until_capped(c)
        self.stop()
        self.assertEqual(C.Controller.dry_calls[-1], ORIGINAL)


if __name__ == "__main__":
    unittest.main()
