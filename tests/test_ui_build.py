"""The whole window builds on fake hardware, and quitting leaves no error behind.
Run: python -m unittest discover -s tests"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_loader                                   # noqa: E402


class Window(unittest.TestCase):
    def setUp(self):
        self.A = app_loader.load()
        self.app = app_loader.build_window()
        self.addCleanup(app_loader.close_window, self.app)

    def test_every_tab_builds_and_can_be_shown(self):
        for name in self.A.TABS:
            self.app._show_tab(name)
            self.app.update_idletasks()
            self.assertTrue(self.app.tabs[name].winfo_children(), name)

    def test_the_window_never_touches_the_real_settings(self):
        from argus import app_paths
        self.assertIn("argus-ui-", app_paths.DATA_DIR)

    def test_quitting_from_the_poll_stops_it_without_an_error(self):
        app = self.app
        app._omen = mock.Mock()
        app._stop_show_evt = None
        app.ui_queue.put(app.quit_app)                       # how the tray's Quit arrives
        with mock.patch.object(self.A, "save_settings"), mock.patch.object(self.A.log, "exception") as err, \
                mock.patch.object(app, "after") as after:
            app._poll()
        err.assert_not_called()
        after.assert_not_called()                            # nothing is scheduled on a destroyed window


class CustomCurves(unittest.TestCase):
    """Only offered on a GPU they were tested on. Afterburner's presence and files are faked."""
    NAME = "C:/x/VEN_10DE&DEV_{}&SUBSYS_00000000&REV_A1&BUS_1&DEV_0&FN_0.cfg"

    def build(self, cfg):
        app_loader.load()
        from argus import gpu_curves
        for p in (mock.patch.object(gpu_curves, "available", return_value=True),
                  mock.patch.object(gpu_curves, "list_profiles", return_value=[]),
                  mock.patch.object(gpu_curves.ct, "cfg_path", return_value=cfg)):
            p.start()
            self.addCleanup(p.stop)
        app = app_loader.build_window()
        self.addCleanup(app_loader.close_window, app)
        return app, gpu_curves

    def test_a_tested_gpu_gets_the_controls(self):
        app, g = self.build(self.NAME.format("2D98"))
        self.assertEqual(g.device_id(), "2D98")
        self.assertTrue(hasattr(app, "gc_off"))

    def test_another_gpu_does_not_and_nothing_is_written(self):
        app, g = self.build(self.NAME.format("1234"))
        self.assertFalse(hasattr(app, "gc_off"))
        self.assertTrue(hasattr(app, "gc_test_btn"))                 # the user's own curves can still be tested
        with mock.patch.object(g.ct, "write_profile") as write, self.assertRaises(ValueError):
            g.build_custom(100, 925)
        write.assert_not_called()

    def test_an_unreadable_name_counts_as_untested(self):
        _, g = self.build("C:/x/other.cfg")
        self.assertFalse(g.custom_supported())


if __name__ == "__main__":
    unittest.main()
