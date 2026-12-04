"""Calm-tick scheduling and the cached BIOS call path. Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import controller as C                      # noqa: E402
from argus import hp_bios                              # noqa: E402
from test_controller import make            # noqa: E402


def calm_controller(**kw):
    c = make()
    c.ui_visible = False
    c._ema_cpu = 45.0
    c._lead_calc_ppt = 6.0
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def run_ticks(c, n=C.CALM_N + 1):
    return [c._tick_period() for _ in range(n)]


class TickPeriodTests(unittest.TestCase):
    def test_visible_window_is_always_fast(self):
        c = calm_controller(ui_visible=True)
        self.assertTrue(all(p == C.TICK_S for p in run_ticks(c)))

    def test_hidden_cool_steady_slows_after_n_ticks(self):
        ps = run_ticks(calm_controller())
        self.assertEqual(ps[0], C.TICK_S)
        self.assertEqual(ps[-1], C.CALM_TICK_S)

    def test_battery_is_slower_still(self):
        self.assertEqual(run_ticks(calm_controller(_on_batt=True))[-1], C.CALM_TICK_BATT_S)

    def test_game_target_mode_and_critical_stay_fast(self):
        for kw in ({"_game": "x.exe"}, {"_boosting": True}, {"_critical": True}, {"mode": C.MODE_TARGET}):
            self.assertEqual(run_ticks(calm_controller(**kw))[-1], C.TICK_S, kw)

    def test_warm_stays_fast(self):
        self.assertEqual(run_ticks(calm_controller(_ema_cpu=C.CALM_MAX_C + 1))[-1], C.TICK_S)

    def test_a_temperature_or_power_change_returns_to_fast(self):
        c = calm_controller()
        run_ticks(c)
        self.assertEqual(c._tick_period(), C.CALM_TICK_S)
        c._ema_cpu = 50.0                                  # +5 C
        self.assertEqual(c._tick_period(), C.TICK_S)
        c = calm_controller()
        run_ticks(c)
        c._lead_calc_ppt = 30.0                            # power jump
        self.assertEqual(c._tick_period(), C.TICK_S)

    def test_wake_makes_next_tick_immediate_and_visible(self):
        c = calm_controller()
        c.wake()
        self.assertTrue(c.ui_visible)
        self.assertTrue(c._wake_evt.is_set())


class EcoTests(unittest.TestCase):
    def test_thread_eco_is_a_noop_in_dry_run(self):
        from argus import priority
        self.assertFalse(priority.set_eco_this_thread(True))

    def test_no_process_wide_eco_function_remains(self):
        from argus import priority
        self.assertFalse(hasattr(priority, "set_eco"))     # the control/sensor threads must never be throttled


class LoopTests(unittest.TestCase):
    def test_wake_cuts_a_sleeping_loop_short_and_stop_ends_it(self):
        import threading
        import time
        c = calm_controller()
        c._tick = lambda: setattr(c, "n", getattr(c, "n", 0) + 1)
        c._tick_period = lambda: 30.0                      # a very long calm period
        t = threading.Thread(target=c._loop, daemon=True)
        t.start()
        time.sleep(0.3)
        self.assertEqual(c.n, 1)                           # first tick ran, now asleep
        c.wake()
        time.sleep(0.3)
        self.assertEqual(c.n, 2)                           # woken immediately, not after 30 s
        c._stop_evt.set()
        c._wake_evt.set()                                  # what Controller.stop() does before joining
        t.join(2)
        self.assertFalse(t.is_alive())

    def test_late_ticks_keep_a_minimum_gap(self):
        import threading
        import time
        c = calm_controller()
        stamps = []

        def slow_tick():
            stamps.append(time.monotonic())
            time.sleep(0.15)                               # takes longer than the 0.1 s period
        c._tick = slow_tick
        c._tick_period = lambda: 0.1
        t = threading.Thread(target=c._loop, daemon=True)
        t.start()
        time.sleep(0.9)
        c._stop_evt.set()
        c._wake_evt.set()
        t.join(2)
        gaps = [b - a - 0.15 for a, b in zip(stamps, stamps[1:])]
        self.assertTrue(gaps and min(gaps) >= C.MIN_TICK_GAP_S * 0.8, gaps)


def with_sensors(c):
    import types
    c.sensors = types.SimpleNamespace(
        get=lambda: {"cpu": None, "cpu_t": -1e9, "gpu": None, "gpu_t": -1e9},
        watch_gpu=False, gaming=False, economy=False)
    c._battery_reader = None
    c.nvsvc = None
    c.bios = types.SimpleNamespace(fan_levels=lambda: (10, 10), max_fan=lambda: False,
                                   set_fan_levels=lambda *a: None, release_to_bios=lambda: None,
                                   set_hp_mode=lambda *a: None)
    return c


class CalmCadenceTests(unittest.TestCase):
    def test_slow_work_runs_every_calm_tick(self):
        c = with_sensors(calm_controller())
        seen = []
        c._update_power = lambda: seen.append("power")
        c._update_game = lambda: seen.append("game")
        c._tick_dt = 1.0                                    # a calm 1 s tick
        for n in (1, 2):                                    # ticks that are NOT multiples of 3
            c._tick_n = n
            seen.clear()
            c._tick()
            self.assertIn("game", seen, n)
            self.assertIn("power", seen, n)

    def test_fast_ticks_keep_the_old_every_third_cadence(self):
        c = with_sensors(calm_controller(ui_visible=True))
        seen = []
        c._update_game = lambda: seen.append("game")
        c._tick_dt = C.TICK_S
        c._tick_n = 1
        c._tick()
        self.assertNotIn("game", seen)


class FakeOut:
    class _P:
        def __init__(self, v):
            self.Value = v

    def __init__(self, rc, data):
        self._d = {"OutData": self._P(self), "rwReturnCode": self._P(rc), "Data": self._P(data)}
        self.Properties_ = self

    def Item(self, k):
        return self._d[k]


class BiosCacheTests(unittest.TestCase):
    def _bios(self, fast_ok=True):
        b = hp_bios.HpBios.__new__(hp_bios.HpBios)
        import threading
        b._lock = threading.Lock()
        b._cache = None
        b._fast = fast_ok
        calls = {"fast": 0, "plain": 0}
        b._exec = lambda ct, d: (calls.__setitem__("fast", calls["fast"] + 1) or (0, [2, 0]))
        b._exec_plain = lambda ct, d: (calls.__setitem__("plain", calls["plain"] + 1) or (0, [2, 0]))
        return b, calls

    def test_fast_path_used_when_verified(self):
        b, calls = self._bios(True)
        self.assertEqual(b.call(hp_bios.GET_FAN_COUNT), [2, 0])
        self.assertEqual(calls, {"fast": 1, "plain": 0})

    def test_plain_path_when_not_verified(self):
        b, calls = self._bios(False)
        b.call(hp_bios.GET_FAN_COUNT)
        self.assertEqual(calls, {"fast": 0, "plain": 1})

    def test_failure_on_plain_path_drops_cache_and_raises(self):
        b, _ = self._bios(False)
        b._cache = object()
        b._exec_plain = lambda ct, d: (_ for _ in ()).throw(RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            b.call(hp_bios.GET_FAN_COUNT)
        self.assertIsNone(b._cache)

    def test_failing_fast_path_falls_back_to_plain_for_good(self):
        b, calls = self._bios(True)
        b._exec = lambda ct, d: (_ for _ in ()).throw(RuntimeError("boom"))
        self.assertEqual(b.call(hp_bios.GET_FAN_COUNT), [2, 0])    # answered by the plain path
        self.assertFalse(b._fast)
        b.call(hp_bios.GET_FAN_COUNT)
        self.assertEqual(calls["plain"], 2)

    def test_self_check_reuses_the_cache_across_commands(self):
        b, _ = self._bios(True)
        seen = []
        b._exec = lambda ct, d: (seen.append(ct) or (0, [ct, 0]))
        b._exec_plain = lambda ct, d: (0, [ct, 0])
        b._verify_fast_path()
        self.assertTrue(b._fast)
        self.assertEqual(seen, [hp_bios.GET_FAN_COUNT, hp_bios.GET_MAX_FAN, hp_bios.GET_FAN_COUNT])

    def test_self_check_disables_cache_on_mismatch_or_error(self):
        b, _ = self._bios(True)
        b._exec = lambda ct, d: (0, [3, 0])
        b._exec_plain = lambda ct, d: (0, [2, 0])
        b._verify_fast_path()
        self.assertFalse(b._fast)
        b._exec = lambda ct, d: (0, [2, 0])
        b._verify_fast_path()
        self.assertTrue(b._fast)
        b._exec = lambda ct, d: (_ for _ in ()).throw(RuntimeError("x"))
        b._verify_fast_path()
        self.assertFalse(b._fast)


if __name__ == "__main__":
    unittest.main()
