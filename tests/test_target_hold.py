"""Tests for temperature-target mode: the TargetHold loop alone, against a simulated laptop,
and inside the controller. Run: python -m unittest discover -s tests -v
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                      # noqa: E402
from argus import target_hold as T                     # noqa: E402
from argus.hp_bios import LEVEL_MAX               # noqa: E402
from test_controller import CURVE, MAXED, make   # noqa: E402


class Plant:
    """A crude laptop: the temperature chases a steady state that falls as the fan level rises.
    steady = ambient + watts * (1.8 - 0.02 * level), with a 20 s time constant."""

    def __init__(self, temp=45.0, watts=45.0, ambient=30.0, tau=20.0):
        self.temp, self.watts, self.ambient, self.tau = temp, watts, ambient, tau

    def step(self, level, dt):
        steady = self.ambient + self.watts * (1.8 - 0.02 * level)
        self.temp += (steady - self.temp) * dt / self.tau


def run(plant, target, seconds, dt=0.5, start_level=30, backstop=lambda t: 0):
    hold, trace = T.TargetHold(), []
    for _ in range(int(seconds / dt)):
        level = hold.update(plant.temp, target, dt, start_level, backstop(plant.temp))
        plant.step(level, dt)
        trace.append((plant.temp, level))
    return trace


class HoldLoop(unittest.TestCase):
    def test_settles_on_the_target_and_stays_steady(self):
        trace = run(Plant(temp=60), 75, 900)
        tail = trace[-200:]
        self.assertTrue(all(abs(t - 75) <= 2.0 for t, _ in tail), [round(t, 1) for t, _ in tail[::40]])
        self.assertLess(max(l for _, l in tail) - min(l for _, l in tail), 3)      # no surging

    def test_cools_a_hot_start_without_going_past_full_speed(self):
        trace = run(Plant(temp=92), 75, 900)
        self.assertLessEqual(max(l for _, l in trace), LEVEL_MAX)
        self.assertLessEqual(abs(trace[-1][0] - 75), 2.0)

    def test_follows_a_load_step(self):
        plant = Plant(temp=60, watts=30)
        run(plant, 75, 600)
        plant.watts = 60                                        # heavy game starts
        trace = run(plant, 75, 900, start_level=30)
        self.assertLess(max(t for t, _ in trace), 90)
        self.assertLessEqual(abs(trace[-1][0] - 75), 2.5)

    def test_unreachable_target_ends_at_full_speed(self):
        trace = run(Plant(temp=70, watts=90), 60, 600)          # can't be cooled that far
        self.assertEqual(trace[-1][1], LEVEL_MAX)

    def test_idle_laptop_rests_at_the_floor(self):
        trace = run(Plant(temp=40, watts=5), 80, 1200)
        self.assertEqual(trace[-1][1], T.FLOOR)

    def test_fans_speed_up_faster_than_they_slow_down(self):
        h = T.TargetHold()
        h.update(80, 75, 0.5, 30)
        up = h.level - 30
        h2 = T.TargetHold()
        h2.update(70, 75, 0.5, 30)
        down = 30 - h2.level
        self.assertGreater(up, down * 3)

    def test_rate_limits_hold(self):
        h, prev = T.TargetHold(), None
        for temp in (50, 95, 50, 95, 50):
            lvl = h.update(temp, 75, 0.5, 30)
            if prev is not None:
                self.assertLessEqual(lvl - prev, T.MAX_UP * 0.5 + 1)
                self.assertLessEqual(prev - lvl, T.MAX_DOWN * 0.5 + 1)
            prev = lvl

    def test_dead_band_holds_still(self):
        h = T.TargetHold()
        h.update(75, 75, 0.5, 33)
        self.assertEqual(h.update(75.9, 75, 0.5, 33), 33)
        self.assertEqual(h.update(74.2, 75, 0.5, 33), 33)

    def test_backstop_curve_applies_only_far_above_target(self):
        h = T.TargetHold()
        self.assertEqual(h.update(82, 75, 0.5, 20, backstop_level=45), 22)      # 7 C over: not yet
        h2 = T.TargetHold()
        self.assertEqual(h2.update(84, 75, 0.5, 20, backstop_level=45), 45)     # 9 C over: curve minimum

    def test_never_below_floor_or_above_max(self):
        h = T.TargetHold()
        h.set(5)
        self.assertEqual(h.level, T.FLOOR)
        h.set(999)
        self.assertEqual(h.level, LEVEL_MAX)


class InTheController(unittest.TestCase):
    def target_controller(self, temp, **over):
        c = make(mode="target", target_temp_c=75, **over)
        c._ctrl_temp = temp
        return c

    def test_target_mode_returns_one_level_for_both_fans(self):
        c = self.target_controller(70)
        a, b = c._decide("AMD")
        self.assertEqual(a, b)
        self.assertGreaterEqual(a, T.FLOOR)

    def test_starts_from_what_the_curve_says(self):
        c = self.target_controller(65)
        self.assertEqual(c._decide("AMD"), (C.curve_level(CURVE, 65),) * 2)

    def test_hotter_than_target_speeds_the_fans_up_each_tick(self):
        c = self.target_controller(78)                          # 3 C over (the curve alone is not maxed here)
        first = c._decide("AMD")[0]
        c._hold_t -= 1.0
        self.assertGreater(c._decide("AMD")[0], first)

    def test_critical_temperature_still_forces_full_speed_then_eases_down(self):
        c = self.target_controller(C.CRITICAL["AMD"][0])
        self.assertEqual(c._decide("AMD"), MAXED)
        c._ctrl_temp = 70                                       # cooled, but latch holds until 85
        c._critical = False
        lvl = c._decide("AMD")[0]
        self.assertGreater(lvl, 50)                             # resumes near full speed, not at the floor

    def test_stale_sensor_hands_back_to_bios(self):
        c = self.target_controller(70)
        c._last_valid_cpu_t = time.monotonic() - (C.SENSOR_STALE_S + 1)
        self.assertIsNone(c._decide("AMD"))

    def test_changing_mode_restarts_the_loop(self):
        c = self.target_controller(70)
        c._decide("AMD")
        self.assertIsNotNone(c._hold.level)
        c._cmds.put(("mode", "auto"))
        c._drain_commands()
        self.assertIsNone(c._hold.level)

    def test_target_can_be_changed_live(self):
        c = self.target_controller(70)
        c._cmds.put(("target_temp", 65))
        c._drain_commands()
        self.assertEqual(c.target_c, 65)

    def test_game_boost_max_fans_still_win(self):
        c = self.target_controller(60)
        c._boosting = True
        self.assertEqual(c._decide("AMD"), MAXED)

    def test_load_anticipation_counts_toward_the_temperature(self):
        a, b = self.target_controller(74), self.target_controller(74)
        b._lead = 6                                             # power just jumped: acts like 80 C
        a._decide("AMD")
        b._decide("AMD")
        a._hold_t -= 1.0
        b._hold_t -= 1.0
        self.assertGreater(b._decide("AMD")[0], a._decide("AMD")[0])


if __name__ == "__main__":
    unittest.main()
