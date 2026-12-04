"""The first-run setup window. Run: python -m unittest discover -s tests"""
import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_loader                                   # noqa: E402

from argus import capabilities, presets, settings_check     # noqa: E402


class NewInstallsOnly(unittest.TestCase):
    def test_a_new_install_has_not_seen_it_and_an_existing_one_is_not_asked(self):
        A = app_loader.load()
        from argus.app_settings import DEFAULTS
        self.assertIs(DEFAULTS["welcome_done"], False)
        self.assertIs(settings_check.upgrade(None, copy.deepcopy(DEFAULTS))["welcome_done"], False)
        self.assertIs(settings_check.upgrade({"mode": "auto"}, copy.deepcopy(DEFAULTS))["welcome_done"], True)
        # a new install that was cut off before setup finished sees it again
        s = settings_check.upgrade({"welcome_done": False}, copy.deepcopy(DEFAULTS))
        self.assertIs(s["welcome_done"], False)
        self.assertTrue(A)


class Wizard(unittest.TestCase):
    def build(self, support=None, **settings):
        app_loader.load()
        app = app_loader.build_window(dict({"welcome_done": False}, **settings))
        self.addCleanup(app_loader.close_window, app)
        if support:
            app.support = support
        for name in ("show_window", "_update_tray_menu"):
            patcher = mock.patch.object(app, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.saved = []
        for module in ("tab_settings", "tab_fans"):
            patcher = mock.patch(f"argus.{module}.save_settings", lambda s: self.saved.append(copy.deepcopy(s)))
            patcher.start()
            self.addCleanup(patcher.stop)
        app.ctrl.sent.clear()
        app.open_welcome()
        return app, app._welcome

    def finish(self, wizard):
        while wizard.winfo_exists():
            wizard.forward()

    def test_every_page_builds_and_back_returns(self):
        _, w = self.build()
        self.assertEqual(w.pages, ["found", "fans", "everyday", "games"])
        for _ in w.pages[1:]:
            w.forward()
            self.assertTrue(w.body.winfo_children())
        self.assertEqual(w.next_btn.cget("text"), "Finish")
        w.back()
        self.assertEqual(w.page, 2)

    def test_nothing_changes_when_it_is_skipped(self):
        app, w = self.build(mode="bios")
        before = copy.deepcopy(app.settings)
        w.style.set("Quiet")
        w.values["cooler_idle"].set(True)
        w.close()
        self.assertEqual(app.ctrl.sent, [])
        self.assertEqual(app.settings, dict(before, welcome_done=True))
        self.assertTrue(self.saved[-1]["welcome_done"])

    def test_finishing_applies_the_style_and_the_switches(self):
        app, w = self.build(mode="bios", cooler_idle=False, heat_guard=True)
        w.style.set("Cool")
        w.values["cooler_idle"].set(True)
        w.values["heat_guard"].set(False)
        self.finish(w)
        self.assertEqual(app.settings["mode"], "auto")
        self.assertEqual([p[1] for p in app.settings["curve"]], presets.PRESETS["Performance"])
        self.assertEqual((app.settings["cooler_idle"], app.settings["heat_guard"]), (True, False))
        sent = [name for name, _ in app.ctrl.sent]
        self.assertLess(sent.index("curve"), sent.index("mode"))
        self.assertIn("cooler_idle", sent)
        self.assertIn("heat_guard", sent)
        self.assertTrue(app.settings["welcome_done"])

    def test_leaving_the_fans_to_hp(self):
        app, w = self.build(mode="auto")
        curve = copy.deepcopy(app.settings["curve"])
        w.style.set("hp")
        self.finish(w)
        self.assertEqual((app.settings["mode"], app.settings["curve"]), ("bios", curve))

    def test_running_it_again_keeps_your_own_curve_unless_you_choose_another(self):
        own = [[45, 1900], [55, 2100], [65, 3000], [75, 4000], [85, 5500]]
        app, w = self.build(welcome_done=True, mode="manual", curve=copy.deepcopy(own))
        self.assertEqual(w.style.get(), "keep")
        self.finish(w)
        self.assertEqual((app.settings["mode"], app.settings["curve"]), ("manual", own))
        self.assertEqual(app.ctrl.sent, [])

    def test_an_untested_laptop_gets_no_fan_or_power_choices_and_no_permission(self):
        for status in (capabilities.UNVERIFIED, capabilities.UNSUPPORTED):
            app, w = self.build(capabilities.Support(status, "Some Laptop", "ABCD"), mode="auto")
            self.assertEqual(w.pages, ["found", "everyday", "games"])
            self.assertEqual(sorted(w.values), ["alerts_enabled", "close_to_tray"])
            self.finish(w)
            self.assertEqual(app.settings["unverified_ok"], "")
            self.assertNotIn("allow_model", [name for name, _ in app.ctrl.sent])

    def test_only_one_window_opens(self):
        app, w = self.build()
        app.open_welcome()
        self.assertIs(app._welcome, w)


if __name__ == "__main__":
    unittest.main()
