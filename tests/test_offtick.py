"""Slow system work (powercfg, display changes) runs on worker threads, never on the 0.5 s control tick.
The worker path is switched on explicitly here (it is off under ARGUS_DRY_RUN by default so the older tests
stay synchronous). Run: python -m unittest discover -s tests
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import display                                  # noqa: E402
from argus import drr                                      # noqa: E402
from test_controller import make, FakeBios      # noqa: E402
from test_controller_loop import LoopHarness, Sensors   # noqa: E402

ORIGINAL = (0, 4000)        # what the dry-run power plan holds


def reset_dry():
    C.Controller.dry_calls.clear()
    C.Controller.dry_pct_calls.clear()
    C.Controller.dry_scheme_calls.clear()
    C.Controller.dry_pct_scheme_calls.clear()
    C.Controller.dry_pct_value = 99


class Gate:
    """Stands in for _set_procfreqmax: records every write; writes of values in `block_on` wait for go()."""

    def __init__(self, block_on=(), fail_restores=0):
        self.writes = []
        self.block_on = set(block_on)
        self.entered = threading.Event()
        self.go = threading.Event()
        self.fail_restores = fail_restores
        self.lock = threading.Lock()

    def __call__(self, ac, dc, scheme=None):
        with self.lock:
            self.writes.append((ac, dc))
        if ac in self.block_on:
            self.entered.set()
            self.go.wait(20)
        if (ac, dc) == ORIGINAL and self.fail_restores > 0:
            self.fail_restores -= 1
            return False
        C.Controller.dry_calls.append((ac, dc))
        return True


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class Base(unittest.TestCase):
    def setUp(self):
        reset_dry()
        self.c = make()
        self.c._offtick_wait = False         # whatever ARGUS_OFFTICK says: these tests drive the worker path
        self.c._start_workers()
        self.c.bios = FakeBios()
        self.cap_file = os.path.join(os.path.dirname(self.c._state_path), "cpu_cap_restore.txt")
        self.patches = []

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.patches.append(p)

    def gate(self, **kw):
        g = Gate(**kw)
        self.patch(C.Controller, "_set_procfreqmax", staticmethod(g))
        return g

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.c._stop_workers()
        reset_dry()


class TickNeverWaits(Base):
    def test_a_blocked_power_write_does_not_hold_up_the_tick_path(self):
        g = self.gate(block_on={3000})
        t0 = time.monotonic()
        self.c._req_cap(3000, "test")
        self.assertTrue(g.entered.wait(5), "the worker never started the write")
        # the tick-side work while the write is stuck
        self.c._ctrl_temp = 70.0
        for _ in range(20):
            target = self.c._decide("ACPI")
            self.c._apply(target)
            self.c._req_cap(3000, "again")          # even more wishes do not wait either
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(self.c._power_w._running or self.c._power_w._dirty)
        g.go.set()
        self.assertTrue(self.c._power_w.wait_idle(5))

    def test_a_blocked_display_call_does_not_hold_up_the_tick_path(self):
        gate, entered = threading.Event(), threading.Event()
        self.patch(C.Controller, "_apply_refresh", lambda self_, snap=None: (entered.set(), gate.wait(20)))
        self.patch(display, "on_battery", lambda: True)
        self.c._on_batt = None
        t0 = time.monotonic()
        self.c._update_power()
        self.assertTrue(entered.wait(5))
        self.c._on_batt = None
        self.c._update_power()                      # a second power change while the first still runs
        self.assertLess(time.monotonic() - t0, 1.0)
        gate.set()

    def test_the_power_plan_is_not_stuck_behind_a_display_hang(self):
        gate, entered = threading.Event(), threading.Event()
        self.patch(C.Controller, "_apply_refresh", lambda self_, snap=None: (entered.set(), gate.wait(20)))
        self.c._request_refresh()
        self.assertTrue(entered.wait(5))
        self.c._req_cap(3000, "test")
        self.assertTrue(self.c._power_w.wait_idle(5), "the power plan waited behind the display worker")
        self.assertEqual(self.c._cap_now, 3000)
        gate.set()

    def test_the_real_loop_keeps_ticking_while_a_write_hangs(self):
        outer = self

        class Loop(LoopHarness, unittest.TestCase):
            def runTest(self):
                pass
        h = Loop()
        h.setUp()
        g = Gate(block_on={3600})
        try:
            with mock.patch.object(C.Controller, "_set_procfreqmax", staticmethod(g)), \
                    mock.patch.object(C.Controller, "_offtick_mode", staticmethod(lambda: "1")):
                saved = C.HeatGuard.SUSTAIN_S, C.HeatGuard.MIN_INTERVAL_S, C.HeatGuard.RECOVER_S
                C.HeatGuard.SUSTAIN_S, C.HeatGuard.MIN_INTERVAL_S, C.HeatGuard.RECOVER_S = 0.2, 0.2, 0.4
                try:
                    c = h.start()
                    Sensors.temp = 95.0
                    self.assertTrue(g.entered.wait(6), "the guard never asked for a cap")
                    beat = c.snapshot()["mt"]
                    time.sleep(1.0)                  # the write is stuck for this whole second
                    self.assertGreater(c.snapshot()["mt"], beat + 0.5, "the control tick stalled behind the write")
                    self.assertEqual(c.snapshot()["cap_mhz"], 0, "published a cap that is not confirmed yet")
                    Sensors.temp = 50.0
                    g.go.set()
                    self.assertTrue(wait_for(lambda: g.writes[-1] == ORIGINAL, 8), "the cap was never lifted")
                    self.assertTrue(wait_for(lambda: c.snapshot()["cap_mhz"] == 0, 3))
                finally:
                    C.HeatGuard.SUSTAIN_S, C.HeatGuard.MIN_INTERVAL_S, C.HeatGuard.RECOVER_S = saved
                    g.go.set()
                    h.stop()
        finally:
            h.tearDown()
        outer.assertFalse(c.is_alive())


class LatestWins(Base):
    def test_only_the_newest_value_is_written_after_the_one_in_flight(self):
        g = self.gate(block_on={3000})
        self.c._req_cap(3000, "a")
        self.assertTrue(g.entered.wait(5))
        self.c._req_cap(3200, "b")
        self.c._req_cap(3400, "c")
        n_before = len(g.writes)
        g.go.set()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(g.writes[n_before:], [(3400, 3400)])
        self.assertNotIn((3200, 3200), g.writes)
        self.assertEqual(self.c._cap_now, 3400)

    def test_a_clear_requested_during_a_write_wins_over_the_older_value(self):
        g = self.gate(block_on={3000})
        self.c._req_cap(3000, "a")
        self.assertTrue(g.entered.wait(5))
        self.c._req_cap(3300, "b")
        self.c._req_cap(0)
        g.go.set()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertNotIn((3300, 3300), g.writes)
        self.assertEqual(g.writes[-1], ORIGINAL)
        self.assertEqual(self.c._cap_now, 0)
        self.assertFalse(os.path.exists(self.cap_file), "backup left behind after a verified restore")

    def test_apply_then_clear_before_the_worker_starts_writes_nothing(self):
        g = self.gate(block_on={9999})
        self.c._power_w._cond.acquire()           # hold the worker off while both wishes arrive
        try:
            with self.c._off_lock:
                self.c._want_cap, self.c._cap_why, self.c._cap_dirty = 3000, "a", True
                self.c._want_cap, self.c._cap_dirty = 0, True
            self.c._power_w._dirty = True
        finally:
            self.c._power_w._cond.notify_all()
            self.c._power_w._cond.release()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(g.writes, [])
        self.assertFalse(os.path.exists(self.cap_file))

    def test_max_state_wishes_coalesce_the_same_way(self):
        self.c.game_cpu_max_pct = 100
        entered, go = threading.Event(), threading.Event()
        real = C.Controller._set_procthrottlemax_ac
        calls = []

        def slow(pct, scheme=None):
            calls.append(pct)
            if pct == 100 and not entered.is_set():
                entered.set()
                go.wait(20)
            return real(pct, scheme)
        self.patch(C.Controller, "_set_procthrottlemax_ac", staticmethod(slow))
        self.c._req_max_state(True)
        self.assertTrue(entered.wait(5))
        self.c.game_cpu_max_pct = 90
        self.c._req_max_state(True)               # superseded ...
        self.c._req_max_state(False)              # ... by the restore
        go.set()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(calls, [100, 99], "after the game value only the user's own value may be written")
        self.assertIsNone(self.c._pct_now)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.c._state_path), "max_state_restore.txt")))


class ConfirmedState(Base):
    def test_cap_now_and_the_published_value_show_only_what_is_applied(self):
        g = self.gate(block_on={3000})
        self.c._req_cap(3000, "a")
        self.assertTrue(g.entered.wait(5))
        self.assertEqual(self.c._cap_now, 0)
        self.assertEqual(self.c._cap_old(), 3000, "the governor's own value is the wish")
        g.go.set()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(self.c._cap_now, 3000)

    def test_a_failed_write_is_not_reported_as_applied(self):
        def failing(ac, dc, scheme=None):
            return False
        self.patch(C.Controller, "_set_procfreqmax", staticmethod(failing))
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(self.c._cap_now, 0)
        self.assertTrue(os.path.exists(self.cap_file), "the original must stay saved after a failed write")


class RestoreAndRetry(Base):
    def test_a_failed_restore_keeps_the_backup_and_the_retry_finishes_it(self):
        g = self.gate(fail_restores=2)
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(os.path.exists(self.cap_file))
        self.c._req_cap(0)
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(self.c._cap_clear_pending)
        self.assertTrue(os.path.exists(self.cap_file), "backup removed before a verified restore")
        self.assertEqual(self.c._cap_now, 3000, "still capped, and says so")
        self.c._retry_t = -1e9
        self.c._retry_pending(time.monotonic())   # fails again (second planned failure)
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(os.path.exists(self.cap_file))
        self.c._retry_t = -1e9
        self.c._retry_pending(time.monotonic())   # now succeeds
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertFalse(self.c._cap_clear_pending)
        self.assertFalse(os.path.exists(self.cap_file))
        self.assertEqual(self.c._cap_now, 0)
        self.assertEqual(g.writes[-1], ORIGINAL)

    def test_the_retry_does_not_run_when_a_game_wants_the_cap_again(self):
        g = self.gate(fail_restores=1)
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.c._req_cap(0)
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(self.c._cap_clear_pending)
        self.c._req_cap(3300, "new game")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertFalse(self.c._cap_clear_pending)
        self.assertEqual(self.c._cap_now, 3300)
        self.c._retry_t = -1e9
        self.c._retry_pending(time.monotonic())
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(g.writes[-1], (3300, 3300))

    def test_an_existing_backup_is_never_overwritten(self):
        with open(self.cap_file, "w", encoding="utf-8") as f:
            f.write("0,4000")
        self.gate()
        C.Controller.dry_calls.clear()
        self.c._req_cap(2800, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        with open(self.cap_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), "0,4000")
        self.c._req_cap(0)
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertFalse(os.path.exists(self.cap_file))

    def test_game_end_removes_the_cap_at_once(self):
        self.gate()
        self.c._boosting = True
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        t0 = time.monotonic()
        self.c._end_boost()
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(wait_for(lambda: self.c._cap_now == 0 and not os.path.exists(self.cap_file), 2.0))

    def test_restore_all_ends_with_everything_restored(self):
        self.gate()
        self.c.game_cpu_max_pct = 100
        self.c._boosting = True
        self.c._game = "x.exe"
        self.c._req_max_state(True)
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(self.c._pct_now, 100)
        self.c._restore_all()
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(self.c._cap_now, 0)
        self.assertIsNone(self.c._pct_now)
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertFalse(os.path.exists(self.cap_file))


class ShutdownFlush(Base):
    def prepare(self):
        self.c.sensors = mock.Mock()
        self.c._we_set_max = False

    def test_shutdown_restores_before_going_on_but_releases_the_fans_first(self):
        self.prepare()
        g = self.gate()
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(os.path.exists(self.cap_file))
        g.block_on = {0}                          # the restore write (ac == 0) will hang
        done = threading.Event()
        threading.Thread(target=lambda: (self.c._shutdown(), done.set()), daemon=True).start()
        self.assertTrue(g.entered.wait(5), "shutdown never asked for the restore")
        self.assertEqual(self.c.bios.calls[0], ("release",), "fans must be released first, not behind the worker")
        self.assertFalse(done.wait(0.3), "shutdown went on before the restore finished")
        g.go.set()
        self.assertTrue(done.wait(5))
        self.assertEqual(g.writes[-1], ORIGINAL)
        self.assertFalse(os.path.exists(self.cap_file))
        self.assertEqual(self.c._cap_now, 0)
        self.assertFalse(self.c._power_w.is_alive())

    def test_the_flush_waits_a_bounded_time_for_a_hung_worker(self):
        g = self.gate()
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        g.block_on = {0}
        self.c._req_cap(0)                        # the restore write now hangs
        self.assertTrue(g.entered.wait(5))
        t0 = time.monotonic()
        try:
            self.assertFalse(self.c._power_flush(0.4))
        finally:
            g.go.set()
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertFalse(os.path.exists(self.cap_file))     # it finished once it was released


class RefreshJobs(Base):
    def test_refresh_requests_coalesce_and_carry_their_inputs(self):
        gate, entered, seen = threading.Event(), threading.Event(), []

        def fake(self_, snap=None):
            seen.append(snap)
            entered.set()
            gate.wait(20)
        self.patch(C.Controller, "_apply_refresh", fake)
        self.c._on_batt = True
        self.c.battery_mode = True
        self.c._request_refresh()                 # runs, blocks
        self.assertTrue(entered.wait(5))
        self.c._on_batt = False
        self.c._request_refresh()                 # replaced by the next one before it starts
        self.c._on_batt = True
        self.c.battery_hz = 48
        self.c._request_refresh()
        gate.set()
        self.assertTrue(self.c._display_w.wait_idle(5))
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[0]["saving"] and seen[0]["hz"] == 60)
        self.assertTrue(seen[1]["saving"] and seen[1]["hz"] == 48 and seen[1]["on_batt"] is True)

    def test_the_worker_publishes_the_dynamic_refresh_status(self):
        self.patch(display, "internal_display", lambda: "DISPLAY1")
        self.patch(display, "get_refresh", lambda dev: 60)
        self.patch(display, "max_refresh", lambda dev: 144)
        self.patch(display, "set_refresh", lambda dev, hz: True)
        self.patch(drr, "set_dynamic", lambda *a, **k: 0)
        self.patch(drr, "state", lambda: {"dynamic": True})
        self.c._on_batt = True
        self.c.battery_mode = True
        self.c.battery_refresh = True
        self.c._request_refresh()
        self.assertTrue(self.c._display_w.wait_idle(5))
        self.assertEqual(self.c.drr_status, "on")


class WorkerSurvives(Base):
    def test_an_exception_in_a_pass_does_not_kill_the_worker(self):
        calls = []

        def boom(self_, mhz, why=""):
            calls.append(mhz)
            if len(calls) == 1:
                raise RuntimeError("powercfg exploded")
        self.patch(C.Controller, "_cap_apply", boom)
        self.c._req_cap(3000, "a")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertTrue(self.c._power_w.is_alive())
        self.c._req_cap(3100, "b")
        self.assertTrue(self.c._power_w.wait_idle(5))
        self.assertEqual(calls, [3000, 3100])

    def test_an_exception_escaping_the_pass_is_logged_and_the_loop_goes_on(self):
        n = []

        def work():
            n.append(1)
            if len(n) == 1:
                raise ValueError("x")
        w = C.OffTickWorker("t", work)
        w.start()
        try:
            w.poke()
            self.assertTrue(w.wait_idle(5))
            w.poke()
            self.assertTrue(w.wait_idle(5))
            self.assertEqual(len(n), 2)
            self.assertEqual(w.errors, 1)
            self.assertTrue(w.is_alive())
        finally:
            w.halt()
            w.join(2)


class Stress(Base):
    def test_hammering_wishes_ends_on_the_last_one_and_leaves_no_backup(self):
        self.gate()
        stop = time.monotonic() + 1.5
        i = 0
        last = 0
        while time.monotonic() < stop:
            last = 0 if i % 7 == 6 else 2600 + (i % 13) * 100
            self.c._req_cap(last, "x")
            i += 1
            if i % 50 == 0:
                time.sleep(0.001)
        self.c._req_cap(3300, "final")
        self.assertTrue(self.c._power_w.wait_idle(10))
        self.assertEqual(self.c._cap_now, 3300)
        self.assertEqual(C.Controller.dry_calls[-1], (3300, 3300))
        self.assertTrue(os.path.exists(self.cap_file))
        self.c._req_cap(0)
        self.assertTrue(self.c._power_w.wait_idle(10))
        self.assertEqual(self.c._cap_now, 0)
        self.assertEqual(C.Controller.dry_calls[-1], ORIGINAL)
        self.assertFalse(os.path.exists(self.cap_file), "backup left behind after the final clear")
        self.assertIsNone(self.c._cpu_cap_saved)

    def test_two_threads_hammering_wishes_never_corrupt_the_bookkeeping(self):
        self.gate()
        stop = time.monotonic() + 1.0

        def hammer(base):
            k = 0
            while time.monotonic() < stop:
                self.c._req_cap(0 if k % 5 == 4 else base + (k % 9) * 50, "x")
                self.c._req_max_state(k % 2 == 0)
                k += 1
        ts = [threading.Thread(target=hammer, args=(b,)) for b in (2600, 3600)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.c._req_cap(0)
        self.c._req_max_state(False)
        self.assertTrue(self.c._power_w.wait_idle(10))
        self.assertEqual(self.c._cap_now, 0)
        self.assertEqual(C.Controller.dry_calls[-1], ORIGINAL)
        self.assertEqual(C.Controller.dry_pct_value, 99)
        self.assertFalse(os.path.exists(self.cap_file))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.c._state_path), "max_state_restore.txt")))


class SwitchAndDefaults(unittest.TestCase):
    def test_the_dry_run_default_is_inline_and_the_real_default_is_the_worker(self):
        with mock.patch.dict(os.environ, {"ARGUS_OFFTICK": ""}):
            self.assertEqual(C.Controller._offtick_mode(), "")
            with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}):
                self.assertEqual(C.Controller._offtick_mode(), "1")
                with mock.patch.dict(os.environ, {"ARGUS_OFFTICK": "0"}):
                    self.assertEqual(C.Controller._offtick_mode(), "")

    def test_without_a_running_worker_everything_is_inline(self):
        reset_dry()
        c = make()
        c._power_w = c._display_w = None
        c._req_cap(3000, "x")
        self.assertEqual(C.Controller.dry_calls[-1], (3000, 3000))
        self.assertEqual(c._cap_now, 3000)
        c._req_cap(0)
        self.assertEqual(c._cap_now, 0)
        reset_dry()


if __name__ == "__main__":
    unittest.main()


class CapClearException(unittest.TestCase):
    """If restoring the cap raises (not just returns False), the retry flag must be set."""

    def test_exception_in_restore_keeps_the_retry_flag(self):
        from test_controller import make
        c = make()
        c._cpu_cap_saved = (0, 4000)
        c._cap_now = 3000
        with mock.patch.object(c, "_restore_cap", side_effect=OSError("boom")):
            c._cap_clear()
        self.assertTrue(c._cap_clear_pending)
        self.assertEqual(c._cap_now, 3000)
