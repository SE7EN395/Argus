"""Safety/behaviour tests for the fan controller. Run from the project folder:

    python -m unittest discover -s tests -v

No hardware needed: the BIOS is replaced by a fake that records what it was asked to do.
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scratch                            # noqa: E402

from argus import controller as C                      # noqa: E402
from argus import display                              # noqa: E402
from argus import drr                                  # noqa: E402
from argus import presets                              # noqa: E402
from argus import settings_check                       # noqa: E402
from argus.hp_bios import LEVEL_MAX               # noqa: E402

# Tests never read or change the real screen or power source (tests that need a value fake their own).
display.on_battery = lambda: False
display.internal_display = lambda: None
drr.state = lambda: {}
drr.set_dynamic = lambda *a, **k: 0

CURVE = [[45, 2000], [55, 2800], [65, 3600], [75, 4500], [85, 5500]]
MAXED = (LEVEL_MAX, LEVEL_MAX)


class FakeBios:
    def __init__(self):
        self.calls = []
        self.fail_release = False
        self.maxfan = False

    def set_fan_levels(self, a, b):
        self.calls.append(("levels", a, b))

    def set_hp_mode(self, perf):
        self.calls.append(("mode", perf))

    def max_fan(self):
        return self.maxfan

    def set_max_fan(self, on):
        self.maxfan = on
        self.calls.append(("maxfan", on))

    def release_to_bios(self):
        if self.fail_release:
            raise RuntimeError("wmi busy")
        self.calls.append(("release",))

    def kinds(self):
        return [c[0] for c in self.calls]


def make(**over):
    tmp = scratch.folder()
    settings = {"curve": CURVE, "curve_gpu": CURVE, "manual": [3000, 3000], "mode": "auto",
                "_state_path": os.path.join(tmp, "state.txt"), "game_boost": True,
                "battery_mode": True, "ppt_lead_c": 6,
                "game_afterburner": False, "game_cpu_cap_mhz": 0}   # tests must never touch the machine
    settings.update(over)
    c = C.Controller(settings)
    c.bios = FakeBios()
    c._last_valid_cpu_t = time.monotonic()
    # Hermetic: never look at the real processes of the machine running the tests. A game that is open on
    # the PC running the tests (the real detector would find it) used to switch Game Boost on inside unrelated tests.
    c.games.find = lambda: None
    c.games.last_names = set()
    return c


class CurveLevel(unittest.TestCase):
    def test_interpolates_and_clamps(self):
        self.assertEqual(C.curve_level(CURVE, 45), 20)
        self.assertEqual(C.curve_level(CURVE, 50), 24)        # halfway 2000..2800
        self.assertEqual(C.curve_level(CURVE, 10), 20)        # below the first point
        self.assertEqual(C.curve_level(CURVE, 120), LEVEL_MAX)

    def test_never_decreases_with_temperature(self):
        bad = [[45, 4000], [55, 2000], [65, 3000]]            # a point dragged below its neighbour
        levels = [C.curve_level(bad, t) for t in range(40, 80)]
        self.assertEqual(levels, sorted(levels))

    def test_level_is_capped_at_bios_max(self):
        self.assertEqual(C.curve_level([[40, 9000], [80, 9000]], 60), LEVEL_MAX)


class Decide(unittest.TestCase):
    def test_bios_mode_hands_control_back(self):
        c = make(mode="bios")
        c._ctrl_temp = 70
        self.assertIsNone(c._decide("AMD"))

    def test_stale_cpu_sensor_fails_safe_to_bios(self):
        c = make()
        c._ctrl_temp = 70
        c._last_valid_cpu_t = time.monotonic() - (C.SENSOR_STALE_S + 1)
        self.assertIsNone(c._decide("AMD"))

    def test_critical_latches_with_hysteresis(self):
        c = make()
        on, off = C.CRITICAL["AMD"]
        c._ctrl_temp = on
        self.assertEqual(c._decide("AMD"), MAXED)
        c._ctrl_temp = off + 3                                 # cooler, but not cool enough
        self.assertEqual(c._decide("AMD"), MAXED)
        self.assertTrue(c._critical)
        c._ctrl_temp = off                                     # (the curve itself is maxed here too)
        c._decide("AMD")
        self.assertFalse(c._critical)

    def test_acpi_sensor_uses_lower_critical_point(self):
        temp = C.CRITICAL["ACPI"][0]
        a, b = make(), make()
        a._ctrl_temp = b._ctrl_temp = temp
        a._decide("ACPI")
        b._decide("AMD")
        self.assertTrue(a._critical)
        self.assertFalse(b._critical)

    def test_manual_mode_uses_sliders_clamped(self):
        c = make(mode="manual", manual=[3000, 99999])
        c._ctrl_temp = 50
        self.assertEqual(c._decide("AMD"), (30, LEVEL_MAX))

    def test_auto_follows_curve(self):
        c = make()
        c._ctrl_temp = 65
        self.assertEqual(c._decide("AMD"), (36, 36))

    def test_slows_down_only_after_hysteresis_and_step_by_step(self):
        c = make(hysteresis=3, ramp_down=1)
        c._ctrl_temp = 75
        self.assertEqual(c._decide("AMD")[0], 45)
        c._ctrl_temp = 74                                       # within hysteresis: hold
        self.assertEqual(c._decide("AMD")[0], 45)
        c._ctrl_temp = 55                                       # big drop: one level per call
        self.assertEqual(c._decide("AMD")[0], 44)
        self.assertEqual(c._decide("AMD")[0], 43)

    def test_speeds_up_immediately(self):
        c = make()
        c._ctrl_temp = 55
        c._decide("AMD")
        c._ctrl_temp = 80
        self.assertEqual(c._decide("AMD")[0], C.curve_level(CURVE, 80))

    def test_game_boost_forces_max_unless_saving_battery(self):
        c = make()
        c._boosting, c._ctrl_temp = True, 40
        self.assertEqual(c._decide("AMD"), MAXED)
        c._on_batt = True                                       # battery mode: no max fans
        self.assertNotEqual(c._decide("AMD"), MAXED)

    def test_gpu_curve_test_forces_max(self):
        c = make(mode="bios")
        c._bench = True
        self.assertEqual(c._decide("AMD"), MAXED)

    def test_no_temperature_yet_leaves_bios_in_charge(self):
        c = make()
        c._ctrl_temp = None
        self.assertIsNone(c._decide("AMD"))

    def test_separate_curves_use_their_own_temperatures(self):
        c = make(fans_linked=False)
        c._ctrl_temp, c._ema_cpu, c._ema_gpu = 80, 50, 80
        self.assertEqual(c._decide("AMD"), (C.curve_level(CURVE, 50), C.curve_level(CURVE, 80)))


class LoadAnticipation(unittest.TestCase):
    @staticmethod
    def run_lead(powers, cap=6, dt=0.5):
        p = C.PowerLead()
        return [p.update(w, dt, cap) for w in powers]

    def test_steady_power_adds_nothing(self):
        self.assertTrue(all(v == 0 for v in self.run_lead([30] * 40)))

    def test_sudden_rise_adds_a_head_start_capped_by_the_setting(self):
        out = self.run_lead([10] * 20 + [60] * 6)
        self.assertGreater(out[-1], 2)
        self.assertLessEqual(max(out), 6)
        self.assertLessEqual(max(self.run_lead([10] * 20 + [60] * 6, cap=3)), 3)

    def test_head_start_fades_while_load_continues(self):
        self.assertLess(self.run_lead([10] * 20 + [60] * 80)[-1], 0.5)

    def test_falling_power_never_subtracts(self):
        self.assertTrue(all(v == 0 for v in self.run_lead([60] * 20 + [10] * 20)))

    def test_off_or_missing_power_reading_gives_zero_and_resets(self):
        self.assertEqual(self.run_lead([10] * 20 + [60] * 4, cap=0)[-1], 0)
        p = C.PowerLead()
        p.update(10, 0.5, 6)
        self.assertEqual(p.update(None, 0.5, 6), 0.0)
        self.assertIsNone(p.fast)

    def test_head_start_raises_fan_level(self):
        c = make()
        c._ctrl_temp = 55
        base = c._decide("AMD")[0]
        c._lead = 6
        self.assertGreater(c._decide("AMD")[0], base)

    def test_head_start_does_not_trigger_the_critical_latch(self):
        c = make()
        c._ctrl_temp, c._lead = C.CRITICAL["AMD"][0] - 1, 6
        c._decide("AMD")
        self.assertFalse(c._critical)


class Apply(unittest.TestCase):
    def test_none_releases_once(self):
        c = make()
        c._apply(None)
        c._apply(None)
        self.assertEqual(c.bios.kinds().count("release"), 1)

    def test_failed_release_is_retried(self):
        c = make()
        c.bios.fail_release = True
        c._apply(None)
        c.bios.fail_release = False
        c._apply(None)
        self.assertEqual(c.bios.kinds().count("release"), 1)

    def test_writes_only_when_target_changes(self):
        c = make()
        c._apply((30, 30))
        c._apply((30, 30))
        self.assertEqual(c.bios.kinds().count("levels"), 1)
        c._apply((31, 31))
        self.assertEqual(c.bios.kinds().count("levels"), 2)

    def test_rewrites_after_interval_and_sends_keepalive(self):
        c = make()
        c._apply((30, 30))
        c._last_write_t -= C.REWRITE_S + 1
        c._last_keepalive -= C.KEEPALIVE_S + 1
        c.bios.calls.clear()
        c._apply((30, 30))
        self.assertEqual(c.bios.kinds(), ["mode", "levels"])    # HP mode first, then the speed

    def test_resume_forces_everything_to_be_resent(self):
        c = make()
        c._apply((30, 30))
        c._on_resume(120)
        c.bios.calls.clear()
        c._apply((30, 30))
        self.assertEqual(c.bios.kinds(), ["mode", "levels"])
        self.assertIsNone(c._on_batt)


class RestoreEverything(unittest.TestCase):
    def boosting_controller(self):
        c = make()
        c._game, c._boosting, c._we_set_max, c._perf_on = "game.exe", True, True, True
        c.games.find = lambda: "game.exe"
        c.bios.maxfan = True
        return c

    def test_undoes_everything_and_hands_fans_back(self):
        c = self.boosting_controller()
        c._restore_all()
        self.assertEqual(c.mode, C.MODE_BIOS)
        self.assertFalse(c._boosting)
        self.assertFalse(c._perf_on)
        self.assertIn(("maxfan", False), c.bios.calls)
        self.assertIn(("mode", False), c.bios.calls)           # Performance mode off
        self.assertIsNone(c._decide("AMD"))                     # fans left to the BIOS

    def test_boost_stays_off_for_the_running_game_only(self):
        c = self.boosting_controller()
        c._restore_all()
        c._update_game()
        self.assertFalse(c._boosting)                           # same game still running
        c.games.find = lambda: None
        c._game_seen_t -= C.GAME_END_GRACE_S + 5
        c._update_game()                                        # game closed
        c.games.find = lambda: "game.exe"
        c._update_game()                                        # started again
        self.assertTrue(c._boosting)


class RefreshFlag(unittest.TestCase):
    def test_unsupported_result_is_remembered_across_launches(self):
        tmp = scratch.folder()
        state = os.path.join(tmp, "state.txt")
        a = make(_state_path=state)
        self.assertFalse(a._drr_unsupported)
        a._remember_drr_unsupported()
        self.assertTrue(make(_state_path=state)._drr_unsupported)

    def test_retried_after_a_month(self):
        tmp = scratch.folder()
        state = os.path.join(tmp, "state.txt")
        a = make(_state_path=state)
        a._remember_drr_unsupported()
        old = time.time() - (C.Controller.DRR_RETRY_DAYS + 1) * 86400
        os.utime(a._drr_flag, (old, old))
        self.assertFalse(make(_state_path=state)._drr_unsupported)


class BiosObeys(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.c._last_written = (30, 30)
        self.c._last_write_t = time.monotonic() - 60

    def test_restores_when_bios_ignores_fan_speed(self):
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.kinds(), ["mode", "levels"])

    def test_not_while_fans_are_still_spinning_up(self):
        self.c._last_write_t = time.monotonic()
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.calls, [])

    def test_fans_close_to_target_are_fine(self):
        self.c._check_bios_obeys((28, 31), False)
        self.assertEqual(self.c.bios.calls, [])

    def test_cooldown_prevents_repeated_unlocks(self):
        self.c._check_bios_obeys((0, 0), False)
        self.c.bios.calls.clear()
        self.c._last_write_t = time.monotonic() - 60
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.calls, [])

    def test_fans_spinning_down_after_max_fan_is_released_are_not_a_dropout(self):
        self.c._cmds.put(("maxfan", False))
        self.c._drain_commands()
        self.c._last_write_t = time.monotonic() - 60
        self.c._check_bios_obeys((40, 38), False)               # still coming down from full speed
        self.assertNotIn("levels", self.c.bios.kinds())
        self.c._obey_after = 0                                  # ...but a real dropout later is caught
        self.c._check_bios_obeys((0, 0), False)
        self.assertIn("levels", self.c.bios.kinds())

    def test_fans_spinning_up_toward_the_target_are_not_a_dropout(self):
        self.c._last_written = (55, 55)                          # wanted 5500, was 1800: a long ramp
        self.c._check_bios_obeys((20, 20), False)               # first look: no history yet
        self.c.bios.calls.clear()
        self.c._last_write_t = time.monotonic() - 60
        self.c._last_unlock_t = 0
        self.c._check_bios_obeys((37, 37), False)               # now at 3700 and rising
        self.assertEqual(self.c.bios.calls, [])

    def test_fans_spinning_down_toward_the_target_are_not_a_dropout(self):
        self.c._last_written = (18, 18)
        self.c._check_bios_obeys((30, 30), False)
        self.c.bios.calls.clear()
        self.c._last_write_t = time.monotonic() - 60
        self.c._check_bios_obeys((26, 26), False)               # 2600 and falling toward 1800
        self.assertEqual(self.c.bios.calls, [])

    def test_fans_stuck_far_from_target_are_still_a_dropout(self):
        self.c._last_written = (30, 30)
        self.c._check_bios_obeys((0, 0), False)                  # flagged at once (no history)
        self.assertIn("levels", self.c.bios.kinds())
        self.c.bios.calls.clear()
        self.c._last_unlock_t = 0
        self.c._last_write_t = time.monotonic() - 60
        self.c._check_bios_obeys((0, 0), False)                  # still not moving: flagged again
        self.assertIn("levels", self.c.bios.kinds())

    def test_fans_moving_away_from_the_target_are_a_dropout(self):
        self.c._last_written = (40, 40)
        self.c._check_bios_obeys((30, 30), False)
        self.c.bios.calls.clear()
        self.c._last_unlock_t = 0
        self.c._last_write_t = time.monotonic() - 60
        self.c._check_bios_obeys((20, 20), False)                # falling while it should rise
        self.assertIn("levels", self.c.bios.kinds())

    def test_max_fan_mode_is_not_a_dropout(self):
        self.c._check_bios_obeys((55, 55), True)
        self.assertEqual(self.c.bios.calls, [])


class Presets(unittest.TestCase):
    TEMPS = [45, 55, 65, 75, 85]

    def test_every_preset_is_a_valid_safe_curve(self):
        for name, rpms in presets.PRESETS.items():
            self.assertEqual(len(rpms), len(self.TEMPS), name)
            self.assertEqual(rpms, sorted(rpms), name)                    # never slower when hotter
            self.assertTrue(all(0 <= r <= LEVEL_MAX * 100 for r in rpms), name)
            self.assertEqual(rpms[-1], LEVEL_MAX * 100, name)             # full speed by 85 C

    def test_presets_are_ordered_quiet_to_performance(self):
        q, b, p = (presets.PRESETS[n] for n in ("Quiet", "Balanced", "Performance"))
        self.assertTrue(all(a <= c <= d for a, c, d in zip(q, b, p)))

    def test_balanced_is_the_default_curve(self):
        self.assertEqual(presets.PRESETS["Balanced"], [r for _, r in CURVE])

    def test_recognises_presets_and_custom_curves(self):
        pts = presets.points("Quiet", self.TEMPS)
        self.assertEqual(presets.current(pts, pts, True), "Quiet")
        edited = [list(p) for p in pts]
        edited[2][1] += 100
        self.assertIsNone(presets.current(edited, pts, True))
        self.assertEqual(presets.current(pts, edited, True), "Quiet")      # GPU curve ignored when linked
        self.assertIsNone(presets.current(pts, edited, False))             # ...but not when separate

    def test_preset_drives_the_controller_curve(self):
        c = make(curve=presets.points("Performance", self.TEMPS))
        c._ctrl_temp = 45
        self.assertEqual(c._decide("AMD"), (28, 28))


class SettingsValidation(unittest.TestCase):
    DEFAULTS = {"mode": "auto", "curve": CURVE, "manual": [3000, 3000], "close_to_tray": True,
                "battery_hz": 60, "ppt_lead_c": 6, "game_exes": []}

    def clean(self, **bad):
        return settings_check.sanitize({**self.DEFAULTS, **bad}, self.DEFAULTS, 5500, ())[0]

    def test_valid_settings_pass_untouched(self):
        _, changed = settings_check.sanitize(dict(self.DEFAULTS), self.DEFAULTS, 5500, ())
        self.assertEqual(changed, [])

    def test_garbage_is_replaced_or_clamped(self):
        s = self.clean(mode="turbo", curve=[[45, 99999]] * 5, manual=[None, 1], close_to_tray="yes",
                       battery_hz=1000, ppt_lead_c=-3, game_exes=[1])
        self.assertEqual(s["mode"], "auto")
        self.assertEqual(s["curve"][0][1], 5500)
        self.assertEqual(s["manual"], [3000, 3000])
        self.assertIs(s["close_to_tray"], True)
        self.assertEqual(s["battery_hz"], 240)
        self.assertEqual(s["ppt_lead_c"], 0)
        self.assertEqual(s["game_exes"], [])

    def test_unknown_keys_are_kept(self):
        self.assertEqual(self.clean(future_option=7)["future_option"], 7)


if __name__ == "__main__":
    unittest.main()
