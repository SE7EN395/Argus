"""Optional hardware: detected in one place, and the app works without it.
Run: python -m unittest discover -s tests"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["ARGUS_DRY_RUN"] = "1"

import app_loader                                   # noqa: E402
from argus import capabilities                                 # noqa: E402
from argus import controller as C                              # noqa: E402
from argus import hardware                                     # noqa: E402
from argus import sensors                                      # noqa: E402
from test_controller_loop import LoopHarness        # noqa: E402

OTHER_PC = capabilities.Support(capabilities.UNSUPPORTED, "Some Laptop", "ABCD", "GenuineIntel")


def missing_interface():
    raise RuntimeError("HP BIOS WMI interface (hpqBIntM) not found")


class Detect(unittest.TestCase):
    def test_nothing_optional_installed(self):
        f = hardware.detect(OTHER_PC, exists=lambda p: False, presentmon=lambda: None)
        self.assertEqual((f.amd_cpu, f.nvidia, f.afterburner, f.presentmon), (False, False, False, False))
        text = dict(f.summary(OTHER_PC))
        self.assertEqual(text["Fan control"], "monitoring only")
        self.assertIn("not available", text["GPU curves"])

    def test_everything_installed(self):
        f = hardware.detect(None, exists=lambda p: True, presentmon=lambda: "x")
        self.assertEqual((f.amd_cpu, f.nvidia, f.afterburner, f.presentmon), (True, True, True, True))

    def test_a_missing_fan_interface_is_only_an_error_on_a_victus(self):
        self.assertIsInstance(hardware.open_fans(OTHER_PC, missing_interface), hardware.NoFans)
        for support in (None, capabilities.Support(capabilities.VERIFIED, "Victus", "8E5F"),
                        capabilities.Support(capabilities.UNVERIFIED, "Victus", "FFFF")):
            with self.assertRaises(RuntimeError):
                hardware.open_fans(support, missing_interface)

    def test_an_intel_pc_never_tries_the_amd_sensor(self):
        s = sensors.FastSensors()
        s.use_amd = False
        with mock.patch.object(s, "_make_amd") as make:
            self.assertIsNone(s._start_amd())
            for _ in range(3):
                self.assertIsNone(s._service_amd(None, None))
                s._clock = lambda: 1e12
        make.assert_not_called()


class MonitorOnly(LoopHarness, unittest.TestCase):
    def test_a_pc_without_the_hp_interface_still_monitors(self):
        C.HpBios = missing_interface
        c = self.start(support=OTHER_PC)
        self.wait(lambda: c.snapshot().get("cpu") == 50.0, "no temperature was published")
        self.assertIsNone(c.snapshot().get("error"))
        self.assertEqual(c.snapshot().get("fan1"), None)
        self.assertFalse(c.sensors.use_amd)
        self.stop()


class HeatGuardMonitorOnly(unittest.TestCase):
    def guard_step(self, support):
        c = C.Controller.__new__(C.Controller)
        c.support, c.guard_enabled, c._boosting, c._bench, c._ema_cpu = support, True, False, False, 99.0
        c._guard = mock.Mock(limit_c=92.0)
        c._guard.update.return_value = 3000
        c.alerter = mock.Mock()
        with mock.patch.multiple(c, _cap_old=mock.DEFAULT, _req_cap=mock.DEFAULT, _raise_alerts=mock.DEFAULT,
                                 _why_hot_start=mock.DEFAULT, create=True) as m:
            m["_cap_old"].return_value = 0
            c._guard_step(0.0)
        return m

    def test_no_cap_is_announced_where_none_can_be_set(self):
        m = self.guard_step(OTHER_PC)
        m["_req_cap"].assert_not_called()
        m["_raise_alerts"].assert_not_called()

    def test_it_still_acts_on_a_supported_laptop(self):
        m = self.guard_step(None)
        m["_req_cap"].assert_called_once()
        m["_raise_alerts"].assert_called_once()


class Window(unittest.TestCase):
    def build(self, **found):
        app = app_loader.build_window(features=hardware.Features(**found))
        self.addCleanup(app_loader.close_window, app)
        return app

    def test_gpu_curve_switches_need_afterburner(self):
        without = self.build(afterburner=False)
        self.assertEqual(without.game_ab_cb.switch.cget("state"), "disabled")
        self.assertEqual(without.prof_ab.cget("state"), "disabled")
        self.assertEqual(without.prof_ab_slot.cget("state"), "disabled")

    def test_nvidia_switches_need_an_nvidia_driver(self):
        import customtkinter as ctk
        for found, state in ((False, "disabled"), (True, "normal")):
            app = self.build(nvidia=found)
            controls = [w for row in (app.nv_cb, app.gpu_cb) for w in row.winfo_children()
                        if isinstance(w, (ctk.CTkSwitch, ctk.CTkButton))]
            self.assertEqual(len(controls), 3)                     # two switches and the Control Panel button
            self.assertEqual({w.cget("state") for w in controls}, {state})
            app_loader.close_window(app)

    def test_with_afterburner_they_work(self):
        app = self.build()
        self.assertEqual(app.game_ab_cb.switch.cget("state"), "normal")
        self.assertEqual(app.prof_ab.cget("state"), "normal")


if __name__ == "__main__":
    unittest.main()
