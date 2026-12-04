"""Tests for: minimum fan level, alert wording, refresh-rate message / log spam."""
import logging
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import alerts                                # noqa: E402
from argus import controller as C                       # noqa: E402
from argus import display                               # noqa: E402
from argus import drr                                   # noqa: E402
from argus.hp_bios import LEVEL_MAX                # noqa: E402
from test_controller import make             # noqa: E402

TEMPS = [45, 55, 65, 75, 85]
BALANCED = [[t, r] for t, r in zip(TEMPS, [2000, 2800, 3600, 4500, 5500])]
ZERO_CURVE = [[t, r] for t, r in zip(TEMPS, [0, 2800, 3600, 4500, 5500])]


class MinFanLevel(unittest.TestCase):
    def test_constant(self):
        self.assertEqual(C.MIN_FAN_LEVEL, 10)

    def test_manual_zero_gives_min_level(self):
        c = make(mode="manual", manual=[0, 0])
        c._ctrl_temp = 50
        self.assertEqual(c._decide("AMD"), (10, 10))

    def test_manual_clamps_each_fan_and_never_lowers(self):
        c = make(mode="manual", manual=[0, 3000])
        c._ctrl_temp = 50
        self.assertEqual(c._decide("AMD"), (10, 30))
        c = make(mode="manual", manual=[1000, 5500])
        c._ctrl_temp = 50
        self.assertEqual(c._decide("AMD"), (10, 55))

    def test_zero_rpm_curve_point_gives_min_level_auto(self):
        c = make(curve=ZERO_CURVE, curve_gpu=ZERO_CURVE)
        c._ctrl_temp = 40
        self.assertEqual(c._decide("AMD"), (10, 10))

    def test_zero_rpm_curve_point_gives_min_level_target(self):
        c = make(mode="target", curve=ZERO_CURVE, curve_gpu=ZERO_CURVE)
        c._ctrl_temp = 40
        for _ in range(20):
            res = c._decide("AMD")
            self.assertIsNotNone(res)
            self.assertGreaterEqual(min(res), 10)

    def test_bios_and_stale_sensor_still_hand_back(self):
        c = make(mode="bios", manual=[0, 0])
        c._ctrl_temp = 50
        self.assertIsNone(c._decide("AMD"))
        c = make(mode="manual", manual=[0, 0])
        c._ctrl_temp = 50
        c._last_valid_cpu_t = time.monotonic() - (C.SENSOR_STALE_S + 1)
        self.assertIsNone(c._decide("AMD"))

    def test_critical_and_bench_untouched(self):
        c = make(mode="manual", manual=[0, 0])
        on, _ = C.CRITICAL["AMD"]
        c._ctrl_temp = on
        self.assertEqual(c._decide("AMD"), (LEVEL_MAX, LEVEL_MAX))

    def test_default_curve_outputs_identical_before_and_after(self):
        """_decide_raw is the pre-change logic; the clamp must not alter any output for the
        default (2000 RPM minimum) curve, in auto and target modes."""
        diffs, n = 0, 0
        for mode in ("auto", "target"):
            for linked in (True, False):
                a = make(mode=mode, curve=BALANCED, curve_gpu=BALANCED, fans_linked=linked)
                b = make(mode=mode, curve=BALANCED, curve_gpu=BALANCED, fans_linked=linked)
                seq = list(range(30, 100)) + list(range(100, 30, -1)) + list(range(30, 100, 3))
                for t in seq:
                    for x in (a, b):
                        x._ctrl_temp = t
                        x._ema_cpu = x._ema_gpu = t
                    n += 1
                    if a._decide("AMD") != b._decide_raw("AMD"):
                        diffs += 1
        print(f"\n[sweep] default curve, auto+target, linked+separate: {n} points, {diffs} differences")
        self.assertEqual(diffs, 0)


class AlertWording(unittest.TestCase):
    def fire(self, **kw):
        m = alerts.AlertMonitor()
        m.CPU_SUSTAIN = 0
        m.SENSOR_SUSTAIN = 0
        out = m.check(**kw)
        return out

    def test_cpu_limit_text(self):
        out = self.fire(ctrl_temp=96, cpu=96)
        self.assertEqual(len(out), 1)
        msg = out[0]["message"]
        self.assertIn("normal boost limit", msg)
        self.assertIn("already at full speed", msg)
        self.assertIn("cooling pad", msg)
        self.assertNotIn("Consider the CPU cap", msg)

    def test_cpu_limit_thresholds_unchanged(self):
        self.assertEqual((alerts.AlertMonitor.CPU_ON, alerts.AlertMonitor.CPU_SUSTAIN), (95, 20))
        self.assertEqual(alerts.REPEAT_S, 600)
        self.assertEqual(self.fire(ctrl_temp=94, cpu=94), [])

    def test_sensor_text(self):
        out = self.fire(ctrl_temp=None, cpu=None, controlling=True)
        self.assertEqual(len(out), 1)
        msg = out[0]["message"]
        self.assertIn("handed back to the HP BIOS", msg)
        self.assertNotIn("running without it", msg)


class RefreshMessage(unittest.TestCase):
    def setUp(self):
        self.saved = (display.internal_display, display.get_refresh, display.max_refresh,
                      display.set_refresh, drr.state, drr.set_dynamic, C.DRR_SETTLE_S)
        display.internal_display = lambda: object()
        display.get_refresh = lambda dev: 120
        self.best = 120
        display.max_refresh = lambda dev: self.best
        self.sets = []
        display.set_refresh = lambda dev, hz: self.sets.append(hz) or True
        drr.set_dynamic = lambda *a, **k: 0
        drr.state = lambda: {"dynamic": False}
        C.DRR_SETTLE_S = 0
        self.c = make(battery_mode=True)
        self.c._on_batt = True

    def tearDown(self):
        (display.internal_display, display.get_refresh, display.max_refresh, display.set_refresh,
         drr.state, drr.set_dynamic, C.DRR_SETTLE_S) = self.saved

    def test_status_uses_real_rate_and_behaviour_unchanged(self):
        self.c._apply_refresh()
        self.assertEqual(self.c.drr_status, "not supported by this screen; staying at 120 Hz")
        self.assertIn(120, self.sets)          # still sets the maximum rate on battery

    def test_status_falls_back_when_rate_unknown(self):
        self.best = None
        self.c._apply_refresh()
        self.assertEqual(self.c.drr_status, "not supported by this screen; staying at full refresh rate")

    def test_info_log_once_then_debug(self):
        with self.assertLogs("argus", level="DEBUG") as cm:
            for _ in range(3):
                self.c._apply_refresh()
        recs = [r for r in cm.records if "dynamic refresh unavailable" in r.getMessage()]
        self.assertEqual([r.levelno for r in recs], [logging.INFO, logging.DEBUG, logging.DEBUG])


if __name__ == "__main__":
    unittest.main()
