"""Which laptops may be written to, and the diagnostics added with it. Run through discover."""
import time
import unittest
from unittest import mock

from test_controller import make, FakeBios      # noqa: E402  (sets up the path and dry-run)
from test_controller_loop import LoopHarness, Sensors   # noqa: E402

from argus import capabilities as cap                      # noqa: E402
from argus import controller as C                          # noqa: E402


def info(product="Victus by HP Gaming Laptop 15-fb3xxx", board="8E5F", maker="HP"):
    return {"SystemManufacturer": maker, "SystemProductName": product, "BaseBoardProduct": board,
            "VendorIdentifier": "AuthenticAMD"}


class Detection(unittest.TestCase):
    def test_the_verified_board_gets_everything(self):
        s = cap.detect(read=info)
        self.assertEqual(s.status, cap.VERIFIED)
        self.assertTrue(s.can_control())
        self.assertIsNone(s.message())

    def test_another_victus_needs_confirmation_for_that_very_board(self):
        read = lambda: info("Victus by HP Gaming Laptop 16", "AAAA")
        self.assertFalse(cap.detect(read=read).can_control())
        self.assertFalse(cap.detect("BBBB", read=read).can_control())
        self.assertTrue(cap.detect("aaaa", read=read).can_control())

    def test_other_laptops_and_read_failures_are_monitor_only(self):
        for read in (lambda: info("OMEN by HP 16", "8E5F"), lambda: info(maker="Lenovo"), lambda: {}):
            self.assertFalse(cap.detect("8E5F", read=read).can_control())

        def broken():
            raise OSError("no registry")
        self.assertEqual(cap.detect(read=broken).status, cap.UNKNOWN)


class Guard(unittest.TestCase):
    def guarded(self, status, confirmed=False):
        bios = FakeBios()
        return bios, cap.GuardedBios(bios, cap.Support(status, board="AAAA", confirmed=confirmed), 20)

    def everything(self, g):
        g.set_fan_levels(0, 30)
        g.set_hp_mode(True)
        g.set_max_fan(True)
        g.release_to_bios()

    def test_unsupported_gets_no_writes(self):
        bios, g = self.guarded(cap.UNSUPPORTED, confirmed=True)
        self.everything(g)
        self.assertEqual(bios.calls, [])
        self.assertRaises(PermissionError, g.call, 0x2E, [0, 0])

    def test_confirmed_unverified_is_limited(self):
        bios, g = self.guarded(cap.UNVERIFIED, confirmed=True)
        self.everything(g)
        self.assertEqual(bios.calls, [("levels", 20, 30), ("mode", False), ("maxfan", True), ("release",)])

    def test_verified_passes_everything_through(self):
        bios, g = self.guarded(cap.VERIFIED)
        self.everything(g)
        self.assertEqual(bios.calls[:2], [("levels", 0, 30), ("mode", True)])


class ControllerGate(unittest.TestCase):
    def test_a_monitor_only_laptop_decides_nothing_and_changes_no_power_setting(self):
        c = make()
        c.support = cap.Support(cap.UNSUPPORTED)
        c._ctrl_temp = 90.0
        self.assertIsNone(c._decide("AMD"))
        before = (len(C.Controller.dry_pct_calls), len(C.Controller.dry_calls))
        c.cooler_idle = True
        c._req_max_state(False)
        c._req_cap(3000)
        self.assertEqual((len(C.Controller.dry_pct_calls), len(C.Controller.dry_calls)), before)

    def test_allowing_works_only_for_this_board(self):
        c = make()
        c.support = cap.Support(cap.UNVERIFIED, board="AAAA")
        c._handle_command("allow_model", "BBBB")
        self.assertFalse(c._may_write())
        c._handle_command("allow_model", "AAAA")
        self.assertTrue(c._may_write())


class GuardInTheRealLoop(LoopHarness, unittest.TestCase):
    def run_with(self, status):
        self.start(support=cap.Support(status, board="8E5F"))
        Sensors.temp = 80.0
        time.sleep(0.6)
        self.assertIsNone(self.c.snapshot()["error"])

    def test_the_verified_laptop_still_has_its_fans_driven(self):
        self.run_with(cap.VERIFIED)
        self.wait(lambda: not self.bios.released and self.bios.levels[0] > 30, "fans not driven")
        self.stop()

    def test_an_unsupported_laptop_gets_no_bios_write_even_at_shutdown(self):
        writes = []
        for name in ("set_fan_levels", "set_hp_mode", "set_max_fan", "release_to_bios"):
            setattr(self.bios, name, lambda *a, n=name: writes.append(n))
        self.run_with(cap.UNSUPPORTED)
        self.stop()
        self.assertEqual(writes, [])


class BoostWatch(unittest.TestCase):
    def setUp(self):
        self.c = make(cooler_idle=True)
        self.c._on_batt = False
        self.c._pct_now = self.c.idle_max_pct
        C.Controller.dry_activations = 0

    def feed(self, *clocks, t=1000.0):
        for i, mhz in enumerate(clocks):
            self.c._boost_watch({"cpu_mhz": mhz, "cpu_base_mhz": 3800, "cpu_mhz_t": t + i}, t + i)

    def test_one_high_reading_is_ignored_two_activate_the_plan_again_once(self):
        self.feed(4600, 3000, 4600)
        self.assertEqual(C.Controller.dry_activations, 0)
        self.feed(4600, 4600, 4600, 4600, t=2000.0)
        self.assertEqual(C.Controller.dry_activations, 1)

    def test_quiet_on_battery_and_when_cooler_idle_does_not_hold(self):
        self.c._on_batt = True
        self.feed(4600, 4600)
        self.c._on_batt, self.c._boosting = False, True
        self.feed(4600, 4600)
        self.assertEqual(C.Controller.dry_activations, 0)


class Stalls(unittest.TestCase):
    def watchdog(self, gap, resumed=False, awake_gap=None):
        c = make()
        c._publish(ready=True, target=(30, 30), mt=time.monotonic() - 100)
        if resumed:
            c._resume_signal.set()
        w = C.FanWatchdog(c)
        w._last_check = (time.monotonic() - gap, C._awake_s() - (gap if awake_gap is None else awake_gap))
        bios = FakeBios()
        with self.assertLogs("argus", "INFO") as logs:
            w.check(bios)
        self.assertIn(("release",), bios.calls)          # released in every case
        return logs.records[-1]

    def test_after_sleep_it_is_not_an_error(self):
        self.assertEqual(self.watchdog(600, awake_gap=2).levelname, "INFO")
        self.assertEqual(self.watchdog(2, resumed=True).levelname, "INFO")

    def test_a_frozen_process_on_an_awake_pc_is_a_warning(self):
        self.assertEqual(self.watchdog(44).levelname, "WARNING")

    def test_a_real_hang_is_an_error_with_the_stack(self):
        r = self.watchdog(2)
        self.assertEqual(r.levelname, "ERROR")
        self.assertIn("control thread was at", r.getMessage())

    def test_a_stalled_window_is_recorded_once(self):
        c = make()
        c.ui_beat = (100.0, 0, 1.0)
        with mock.patch.object(C.log, "warning") as warn:
            c._ui_watch(103.5)                  # the hidden window's own pace plus a little: not a stall
            c._ui_watch(105.0)
            c._ui_watch(106.0)
        self.assertEqual(warn.call_count, 1)


if __name__ == "__main__":
    unittest.main()
