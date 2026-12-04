"""Copy diagnostics: what goes into a public issue, and what must never. Run: python -m unittest discover -s tests"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app_loader                                   # noqa: E402
import scratch                                      # noqa: E402

from argus import capabilities, diagnostics, hardware     # noqa: E402

NAMES = ["Zebedee", "ZED-LAPTOP"]
MAIL = "who" + "@" + "example.org"     # built here: the public export refuses any written address
LOG = r"""2026-01-02 10:00:00,001 INFO CPU sensor: AMD Ryzen Master SDK ({'family': '0x19'})
2026-01-02 10:00:01,001 INFO game detected: SecretGame.exe -> boost
2026-01-02 10:00:02,001 WARNING UI thread was unresponsive for 2.4 s
2026-01-02 10:00:03,001 WARNING ALERT CPU is hot: SecretGame.exe is using most of it
2026-01-02 10:00:04,001 ERROR could not open C:\Users\Zebedee\My Stuff\log.txt
2026-01-02 10:00:05,001 ERROR session finish failed
Traceback (most recent call last):
  File "C:\Users\Zebedee\code\argus\sessions.py", line 1, in finish
PermissionError: [Errno 13] Permission denied: 'D:\\Games\\Secret Game\\x.json'
2026-01-02 10:00:06,001 WARNING UI thread was unresponsive for 3.1 s
2026-01-02 10:00:07,001 ERROR command failed: 'My Secret Game.exe' on zed-laptop for MAIL
""".replace("MAIL", MAIL).splitlines()


class Scrub(unittest.TestCase):
    def test_folders_names_addresses_ids_and_programs_are_removed(self):
        for text, expected in (
                (r"open C:\Users\Zebedee\a b\c.txt", "open <path>"),
                ("in 'D:/x/y.json' now", "in '<path>' now"),
                (r"share \\server\folder\file", "share <path>"),
                ("by zebedee on ZED-LAPTOP", "by <name> on <name>"),
                ("mail " + MAIL, "mail <email>"),
                ("user S-1-5-21-1-2-3-1001 plan 381b4222-f694-41f0-9685-ff5bb260df2e", "user <id> plan <id>"),
                ("ran Game.exe then powercfg.exe", "ran <program> then powercfg.exe"),
                ("ran 'My Secret Game.exe'", "ran '<program>'")):
            self.assertEqual(diagnostics.scrub(text, NAMES), expected)

    def test_ordinary_text_and_web_addresses_stay(self):
        for text in ("target (20, 20) actual: 3.5 s", "see http://example.org/x"):
            self.assertEqual(diagnostics.scrub(text, NAMES), text)


class Problems(unittest.TestCase):
    def test_repeats_are_counted_and_the_newest_comes_first(self):
        found = diagnostics.problems(LOG)
        self.assertEqual([(level, count) for _, level, _, count in found],
                         [("ERROR", 1), ("WARNING", 2), ("ERROR", 1), ("ERROR", 1), ("WARNING", 1)])
        self.assertIn("3.1 s", found[1][2])
        self.assertEqual(found[4][2], "ALERT CPU is hot")                   # not the message
        self.assertIn("PermissionError", found[2][2])


class Report(unittest.TestCase):
    def write_log(self):
        path = os.path.join(scratch.folder(), "log.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(LOG))
        return path

    def build(self, state, path):
        support = capabilities.Support(capabilities.UNVERIFIED, "Victus 16", "ABCD", "GenuineIntel", True)
        return diagnostics.report(support, hardware.Features(), state, {"mode": "auto", "games": ["SecretGame.exe"]},
                                  path, NAMES)

    def test_it_describes_the_laptop_without_naming_anything_personal(self):
        text = self.build({"cpu": 55, "cpu_source": "ACPI", "game": "SecretGame.exe", "profile": "Secret Game"},
                          self.write_log())
        for wanted in ("board ABCD", "unverified (control allowed)", "CPU 55 C (sensor ACPI)", "mode=auto",
                       "CPU sensor: AMD Ryzen Master SDK", "UI thread was unresponsive"):
            self.assertIn(wanted, text)
        for private in ("zebedee", "zed-laptop", "secretgame", "secret game", "example.org", "c:\\", "d:\\"):
            self.assertNotIn(private, text.lower())

    def test_no_log_and_no_readings_still_give_a_report(self):
        text = self.build({}, os.path.join(scratch.folder(), "none.txt"))
        self.assertIn("CPU ? C", text)
        self.assertIn("  none", text)


class Button(unittest.TestCase):
    def test_the_report_lands_on_the_clipboard(self):
        app_loader.load()
        app = app_loader.build_window()
        self.addCleanup(app_loader.close_window, app)
        copied = []
        with mock.patch.object(app, "clipboard_clear"), mock.patch.object(app, "clipboard_append", copied.append):
            app.diag_btn.invoke()
        self.assertTrue(copied and copied[0].startswith("Argus "), copied)
        self.assertEqual(app.diag_btn.cget("text"), "Copied")

    def test_a_clipboard_failure_says_so(self):
        app_loader.load()
        app = app_loader.build_window()
        self.addCleanup(app_loader.close_window, app)
        with mock.patch.object(app, "clipboard_clear", side_effect=RuntimeError("busy")), \
                mock.patch.object(app, "_notify") as notify:
            app.diag_btn.invoke()
        notify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
