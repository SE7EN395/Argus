"""Game profiles and the thermal governor: unit tests, a thermal simulation, and the real Controller
thread running an "Alpha Game" and a "Beta Game" session against fakes. Run: python -m unittest discover -s tests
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
from argus.governor import CpuCapGovernor             # noqa: E402
from argus.hp_bios import LEVEL_MAX                   # noqa: E402
from test_controller import make                # noqa: E402
from test_controller_loop import LoopHarness, Sensors   # noqa: E402


BETA = SAMPLE["beta.exe"]
BETA_CAP, BETA_FLOOR = BETA["cpu_cap_mhz"], BETA["floor_mhz"]


# ---- profile data ----------------------------------------------------------------
class ProfileData(unittest.TestCase):
    def test_sample_profiles_are_valid_and_unchanged_by_cleaning(self):
        for key, prof in SAMPLE.items():
            self.assertTrue(key.endswith(".exe") and key == key.lower())
            self.assertEqual(GP.clean(prof), prof, key)

    def test_clean_repairs_garbage(self):
        p = GP.clean({"fan": "turbo", "target_c": 500, "cpu_cap_mhz": -5, "ab_profile": 99, "limit_c": "x",
                      "floor_mhz": 9000, "perf": "yes", "name": 7})
        self.assertEqual(p["fan"], "target")
        self.assertEqual(p["target_c"], 90)
        self.assertEqual(p["ab_profile"], 5)
        self.assertEqual(p["limit_c"], GP.DEFAULT_PROFILE["limit_c"])
        self.assertIs(p["perf"], True)
        self.assertEqual(p["name"], "")

    def test_floor_never_sits_above_the_cap(self):
        self.assertEqual(GP.clean({"cpu_cap_mhz": 2200, "floor_mhz": 2800})["floor_mhz"], 2200)

    def test_clean_all_lowercases_keys_and_drops_non_exes(self):
        out = GP.clean_all({"BETA.EXE": {}, "readme.txt": {}, 5: {}})
        self.assertEqual(list(out), ["beta.exe"])

    def test_resolve_matches_any_running_process_of_the_game(self):
        profiles = GP.clean_all(sample())
        self.assertEqual(GP.resolve(profiles, {"anticheat.helper.exe", "beta.exe"})[0], "beta.exe")
        self.assertEqual(GP.resolve(profiles, {"ALPHA.EXE"})[0], "alpha.exe")
        self.assertEqual(GP.resolve(profiles, {"othergame.exe"}), (None, None))
        self.assertEqual(GP.resolve({}, {"beta.exe"}), (None, None))


# ---- governor ----------------------------------------------------------------------
class Governor(unittest.TestCase):
    def feed(self, gov, temp, seconds, start=0.0, dt=0.5):
        """Feed a constant temperature; returns the list of (time, new cap) changes."""
        changes, t = [], start
        while t < start + seconds:
            new = gov.update(temp, t)
            if new is not None:
                changes.append((round(t, 1), new))
            t += dt
        return changes

    def test_cool_machine_is_left_alone(self):
        self.assertEqual(self.feed(CpuCapGovernor(87, 2600, 3300), 70, 300), [])

    def test_a_short_spike_does_not_lower_the_cap(self):
        g = CpuCapGovernor(87, 2600, 3300)
        self.assertEqual(self.feed(g, 92, CpuCapGovernor.SUSTAIN_S - 2), [])
        self.assertEqual(self.feed(g, 70, 30, start=CpuCapGovernor.SUSTAIN_S), [])

    def test_sustained_heat_steps_the_cap_down_slowly_to_the_floor(self):
        g = CpuCapGovernor(87, 2600, 3300)
        ch = self.feed(g, 92, 200)
        self.assertEqual([c for _, c in ch], [3000, 2700, 2600])
        gaps = [b[0] - a[0] for a, b in zip(ch, ch[1:])]
        self.assertTrue(all(x >= CpuCapGovernor.MIN_INTERVAL_S for x in gaps), gaps)
        self.assertTrue(g.at_floor() and g.lowered)

    def test_uncapped_start_goes_to_a_cap_then_down(self):
        g = CpuCapGovernor(87, 2800, 0)
        ch = self.feed(g, 92, 60)
        self.assertEqual(ch[0][1], CpuCapGovernor.UNCAPPED_START_MHZ)
        self.assertLess(ch[1][1], ch[0][1])

    def test_recovers_to_the_profile_cap_after_a_long_cool_period(self):
        g = CpuCapGovernor(87, 2600, 3300)
        self.feed(g, 92, 200)
        ch = self.feed(g, 65, 900, start=200)
        self.assertEqual(g.cap, 3300)
        self.assertFalse(g.lowered)
        self.assertGreaterEqual(ch[0][0] - 200, CpuCapGovernor.RECOVER_S)       # not at once
        self.assertLessEqual(max(c for _, c in ch), 3300)                       # never past the profile cap

    def test_uncapped_profile_returns_to_uncapped(self):
        g = CpuCapGovernor(87, 2800, 0)
        self.feed(g, 92, 100)
        self.feed(g, 60, 1200, start=100)
        self.assertEqual(g.cap, 0)

    def test_mid_range_temperatures_neither_lower_nor_raise(self):
        g = CpuCapGovernor(87, 2600, 3300)
        self.feed(g, 92, 60)
        before = g.cap
        self.assertEqual(self.feed(g, 80, 300, start=60), [])                   # between limit-10 and limit
        self.assertEqual(g.cap, before)

    def test_missing_temperature_is_ignored(self):
        self.assertIsNone(CpuCapGovernor().update(None, 5.0))

    def test_thermal_simulation_settles_below_the_limit(self):
        """A first-order thermal model: steady temp rises with the allowed CPU clock."""
        def steady(cap):
            return 30 + (min(cap or 5000, 5000) / 5000) * 80          # 5 GHz -> 110 C, 3.3 GHz -> 83 C

        g = CpuCapGovernor(87, 2600, 0)                                # a profile with no cap at all
        temp, t, peak_after_settle, dt = 70.0, 0.0, 0.0, 0.5
        while t < 900:
            g.update(temp, t)
            temp += (steady(g.cap) - temp) * dt / 25.0
            if t > 300:
                peak_after_settle = max(peak_after_settle, temp)
            t += dt
        self.assertLess(peak_after_settle, 90)                          # stays under 90 C
        self.assertGreaterEqual(g.cap, 2600)
        self.assertNotEqual(g.cap, 0)


class BetaNumbers(unittest.TestCase):
    def test_worst_case_stress_still_ends_under_90_with_the_beta_profile(self):
        """A made-up hot laptop under full CPU and GPU load: 84 C steady at 3300 MHz, rising 18 C per GHz.
        Starting at the profile's cap the governor must walk down to a safe one, never below the floor,
        and finish under 90 C."""
        def steady(cap):
            return 84 + (cap - 3300) * 0.018

        g = CpuCapGovernor(BETA["limit_c"], BETA["floor_mhz"], BETA["cpu_cap_mhz"])
        temp, t, dt, peak_late = 70.0, 0.0, 0.5, 0.0
        while t < 1200:
            g.update(temp, t)
            temp += (steady(g.cap) - temp) * dt / 25.0
            if t > 400:
                peak_late = max(peak_late, temp)
            t += dt
        self.assertLess(peak_late, 90)
        self.assertGreaterEqual(g.cap, BETA["floor_mhz"])
        self.assertLess(g.cap, BETA["cpu_cap_mhz"])               # it did have to retreat in this worst case

    def test_normal_play_never_triggers_the_governor(self):
        """Temperatures of an ordinary session, well under the limit. Nothing for the governor to do."""
        g = CpuCapGovernor(BETA["limit_c"], BETA["floor_mhz"], BETA["cpu_cap_mhz"])
        for i, temp in enumerate([60, 64, 68, 72, 76, 70, 66] * 200):
            self.assertIsNone(g.update(temp, i * 0.5))


# ---- controller decisions ------------------------------------------------------------------
def boosting(profile=None, **over):
    c = make(**over)
    c._boosting = True
    c._game = "game.exe"
    if profile:
        c._profile = GP.clean(profile)
        c._profile_key = "game.exe"
    return c


class ProfileDecisions(unittest.TestCase):
    def test_target_profile_holds_its_own_temperature(self):
        c = boosting({"fan": "target", "target_c": 70})
        c._ctrl_temp = 70.0
        a = c._decide("AMD")[0]
        c._hold_t -= 1.0
        self.assertEqual(c._decide("AMD")[0], a)                       # on target: holds
        c._ctrl_temp = 78.0
        c._hold_t -= 1.0
        self.assertGreater(c._decide("AMD")[0], a)                     # above it: speeds up

    def test_each_profile_uses_its_own_target(self):
        quiet, tight = boosting({"fan": "target", "target_c": 85}), boosting({"fan": "target", "target_c": 60})
        for c in (quiet, tight):
            c._ctrl_temp = 70.0
            c._decide("AMD")
            c._hold_t -= 5.0
        self.assertGreater(tight._decide("AMD")[0], quiet._decide("AMD")[0])

    def test_max_profile_runs_full_fans(self):
        c = boosting({"fan": "max"})
        c._ctrl_temp = 40.0
        self.assertEqual(c._decide("AMD"), (LEVEL_MAX, LEVEL_MAX))

    def test_max_profile_on_battery_does_not_max_the_fans(self):
        c = boosting({"fan": "max"})
        c._ctrl_temp, c._on_batt = 40.0, True
        self.assertNotEqual(c._decide("AMD"), (LEVEL_MAX, LEVEL_MAX))

    def test_curve_profile_follows_the_fan_curve_whatever_the_app_mode(self):
        c = boosting({"fan": "auto"}, mode="manual")
        c._ctrl_temp = 65.0
        self.assertEqual(c._decide("AMD"), (C.curve_level(c.curve, 65),) * 2)

    def test_profile_overrides_the_apps_target_mode_and_global_max(self):
        c = boosting({"fan": "auto"}, mode="target", game_fan="max")
        c._ctrl_temp = 65.0
        self.assertEqual(c._decide("AMD"), (C.curve_level(c.curve, 65),) * 2)

    def test_game_without_profile_uses_the_global_game_settings(self):
        c = boosting(None, game_fan="max")
        c._ctrl_temp = 40.0
        self.assertEqual(c._decide("AMD"), (LEVEL_MAX, LEVEL_MAX))
        c2 = boosting(None, game_fan="auto", mode="auto")
        c2._ctrl_temp = 65.0
        self.assertEqual(c2._decide("AMD"), (C.curve_level(c2.curve, 65),) * 2)

    def test_safety_latch_still_wins_over_every_profile(self):
        c = boosting({"fan": "target", "target_c": 90})
        c._ctrl_temp = C.CRITICAL["AMD"][0]
        self.assertEqual(c._decide("AMD"), (LEVEL_MAX, LEVEL_MAX))
        self.assertTrue(c._critical)

    def test_effective_settings_come_from_the_profile_else_global(self):
        c = boosting(SAMPLE["beta.exe"])
        self.assertEqual(c._effective()["cpu_cap_mhz"], BETA_CAP)
        g = boosting(None, game_cpu_cap_mhz=3000, game_perf=False)
        self.assertEqual(g._effective()["cpu_cap_mhz"], 3000)
        self.assertFalse(g._effective()["perf"])


# ---- the real controller thread, game by game --------------------------------------------------
class ProfiledGames(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        C.Controller.dry_calls.clear()
        self.saved_gov = (CpuCapGovernor.SUSTAIN_S, CpuCapGovernor.MIN_INTERVAL_S, CpuCapGovernor.RECOVER_S,
                          CpuCapGovernor.STEP_UP_MHZ)
        CpuCapGovernor.SUSTAIN_S, CpuCapGovernor.MIN_INTERVAL_S = 0.25, 0.25
        CpuCapGovernor.RECOVER_S, CpuCapGovernor.STEP_UP_MHZ = 0.5, 300

    def tearDown(self):
        (CpuCapGovernor.SUSTAIN_S, CpuCapGovernor.MIN_INTERVAL_S, CpuCapGovernor.RECOVER_S,
         CpuCapGovernor.STEP_UP_MHZ) = self.saved_gov
        super().tearDown()

    def profiles(self):
        return sample()

    def test_alpha_profile_runs_uncapped_with_held_temperature(self):
        c = self.start(game_profiles=self.profiles(), game_cpu_cap_mhz=3300)       # global cap must NOT apply
        c.games.last_names = {"alpha.exe"}
        self.found = "alpha.exe"
        self.wait(lambda: c.snapshot().get("boosting") and c.snapshot().get("profile") == "Alpha Game", "no Alpha profile")
        self.wait(lambda: self.bios.perf, "Performance mode off")
        time.sleep(0.3)
        self.assertEqual(C.Controller.dry_calls, [], "the CPU was capped for Alpha Game")
        self.assertEqual(c.snapshot().get("cap_mhz"), 0)
        self.assertNotEqual(self.bios.levels, (LEVEL_MAX, LEVEL_MAX))
        self.stop()

    def test_beta_profile_caps_the_cpu_and_holds_a_lower_temperature(self):
        c = self.start(game_profiles=self.profiles())
        c.games.last_names = {"beta.exe", "anticheat.helper.exe"}
        self.found = "EAAntiCheat.GameServiceLauncher.exe"       # the launcher shows up first
        self.wait(lambda: c.snapshot().get("profile") == "Beta Game", "no Beta Game profile")
        self.wait(lambda: C.Controller.dry_calls[-1:] == [(BETA_CAP, BETA_CAP)], "the Beta Game cap was not applied")
        self.assertTrue(self.bios.perf)
        self.assertEqual(c.snapshot().get("target_c"), c.target_c)
        self.stop()
        self.assertEqual(C.Controller.dry_calls[-1], (0, 4000), "the original power plan was not restored")

    def test_governor_lowers_the_cap_when_the_game_runs_hot_and_restores_it_when_cool(self):
        c = self.start(game_profiles=self.profiles())
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: C.Controller.dry_calls[-1:] == [(BETA_CAP, BETA_CAP)], "no initial cap")
        Sensors.temp = 90.0                                       # sustained over the profile's limit
        self.wait(lambda: c.snapshot().get("cap_mhz") == BETA_FLOOR, "cap never reached the floor")
        self.assertTrue(c.snapshot().get("gov_lowered"))
        caps = [x[0] for x in C.Controller.dry_calls if x != (0, 4000)]
        self.assertEqual(caps, sorted(caps, reverse=True), caps)  # only ever stepped down
        self.assertGreaterEqual(min(caps), BETA_FLOOR)
        Sensors.temp = 55.0
        self.wait(lambda: c.snapshot().get("cap_mhz") == BETA_CAP and not c.snapshot().get("gov_lowered"),
                  "cap never recovered to the profile value", timeout=10)
        self.stop()

    def test_governor_events_are_recorded_in_the_session(self):
        c = self.start(game_profiles=self.profiles())
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        Sensors.temp = 90.0
        self.wait(lambda: 0 < c.snapshot().get("cap_mhz") < BETA_CAP, "governor never acted")
        kinds = [e["kind"] for e in c.recorder.events]
        self.assertIn("profile", kinds)
        self.assertIn("governor", kinds)
        self.stop()

    def test_cap_is_removed_when_the_game_closes(self):
        c = self.start(game_profiles=self.profiles())
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("cap_mhz") == BETA_CAP, "no cap")
        self.found = None
        c.games.last_names = set()
        self.wait(lambda: not c.snapshot().get("boosting"), "boost never ended")
        self.wait(lambda: c.snapshot().get("cap_mhz") == 0 and c.snapshot().get("profile") is None, "cap/profile left on")
        self.assertEqual(C.Controller.dry_calls[-1], (0, 4000))
        self.assertFalse(self.bios.perf)
        self.stop()

    def test_profile_switches_when_the_real_game_process_appears(self):
        c = self.start(game_profiles=self.profiles(), game_cpu_cap_mhz=0)
        self.found = "SomeLauncher.exe"
        c.games.last_names = {"somelauncher.exe"}                  # no profile yet: global settings
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        self.assertIsNone(c.snapshot().get("profile"))
        c.games.last_names = {"somelauncher.exe", "beta.exe"}      # the game itself starts
        self.wait(lambda: c.snapshot().get("profile") == "Beta Game", "profile never switched")
        self.wait(lambda: C.Controller.dry_calls[-1:] == [(BETA_CAP, BETA_CAP)], "Beta Game cap not applied after the switch")
        self.stop()

    def test_unknown_game_uses_the_global_settings(self):
        c = self.start(game_profiles=self.profiles(), game_fan="max", game_cpu_cap_mhz=3000)
        c.games.last_names = {"newgame.exe"}
        self.found = "newgame.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        self.wait(lambda: self.bios.levels == (LEVEL_MAX, LEVEL_MAX), "global max fans not applied")
        self.wait(lambda: C.Controller.dry_calls[-1:] == [(3000, 3000)], "global cap not applied")
        self.assertIsNone(c.snapshot().get("profile"))
        self.stop()

    def test_editing_a_profile_mid_game_takes_effect(self):
        c = self.start(game_profiles=self.profiles())
        c.games.last_names = {"alpha.exe"}
        self.found = "alpha.exe"
        self.wait(lambda: c.snapshot().get("profile") == "Alpha Game", "no profile")
        edited = self.profiles()
        edited["alpha.exe"]["fan"] = "max"
        edited["alpha.exe"]["cpu_cap_mhz"] = 3000
        c.send("profiles", edited)
        self.wait(lambda: self.bios.levels == (LEVEL_MAX, LEVEL_MAX), "edited fan strategy not applied")
        self.wait(lambda: C.Controller.dry_calls[-1:] == [(3000, 3000)], "edited cap not applied")
        self.stop()


if __name__ == "__main__":
    unittest.main()
