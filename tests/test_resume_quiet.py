"""After a resume the EC has dropped manual fan control: a fan dropout then is expected, repaired, and not
announced. Run: python -m unittest discover -s tests
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import controller as C                          # noqa: E402
from test_controller import make                # noqa: E402


class Sensors:
    def __init__(self, fail=False):
        self.reinit = 0
        self.fail = fail

    def request_reinit(self):
        self.reinit += 1
        if self.fail:
            raise RuntimeError("boom")


class ResumeQuiet(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.events = []
        self.c.recorder.event = lambda kind, text: self.events.append((kind, text))
        self.c._last_written = (30, 30)
        self.c._last_write_t = time.monotonic() - 60

    def test_resume_starts_a_quiet_period_and_forgets_the_old_fan_reading(self):
        self.c._obey_prev = ((30, 30), time.monotonic())
        t0 = time.monotonic()
        self.c._on_resume(120)
        self.assertGreaterEqual(self.c._obey_after, t0 + C.RESUME_QUIET_S)
        self.assertLess(self.c._obey_after, time.monotonic() + C.RESUME_QUIET_S + 1)
        self.assertIsNone(self.c._obey_prev)
        self.assertEqual(C.RESUME_QUIET_S, 25)
        self.assertEqual(C.RESUME_ALERT_QUIET_S, 45)

    def test_a_longer_existing_quiet_period_is_not_shortened(self):
        self.c._obey_after = time.monotonic() + 100
        keep = self.c._obey_after
        self.c._on_resume(120)
        self.assertEqual(self.c._obey_after, keep)

    def test_sensors_are_asked_to_reinit_when_they_can(self):
        self.c.sensors = Sensors()
        self.c._on_resume(120)
        self.assertEqual(self.c.sensors.reinit, 1)

    def test_sensors_without_the_method_or_failing_do_not_break_the_resume(self):
        self.c.sensors = object()
        self.c._on_resume(120)
        self.c.sensors = Sensors(fail=True)
        self.c._on_resume(120)                       # logged, swallowed
        self.assertEqual(self.c.sensors.reinit, 1)
        self.assertIsNone(self.c._obey_prev)

    def test_watchdog_is_silent_during_the_quiet_period(self):
        self.c._on_resume(120)
        self.c._last_written = (30, 30)
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.calls, [])
        self.assertEqual(self.c._alerts, [])

    def test_dropout_after_the_quiet_period_but_soon_after_resume_is_repaired_silently(self):
        self.c._on_resume(120)
        self.c._last_written = (30, 30)              # (the resume forgot it; the next apply wrote it again)
        self.c._obey_after = 0                       # the 25 s are over...
        self.c._last_resume_t = time.monotonic() - 30    # ...but it is still within 45 s of the resume
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.kinds(), ["mode", "levels"])       # recovery as always
        self.assertEqual(self.c._alerts, [])                              # no user-facing alert
        self.assertEqual([t for k, t in self.events if k == "dropout"],
                         ["BIOS dropout right after resume (expected); restored"])

    def test_dropout_long_after_resume_still_alerts(self):
        self.c._on_resume(120)
        self.c._last_written = (30, 30)
        self.c._obey_after = 0
        self.c._last_resume_t = time.monotonic() - 60
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual(self.c.bios.kinds(), ["mode", "levels"])
        self.assertEqual([a["kind"] for a in self.c._alerts], ["fan_dropout"])
        self.assertTrue(any("BIOS ignored fan speed" in t for k, t in self.events))

    def test_no_resume_ever_means_the_alert_is_unchanged(self):
        self.assertLess(self.c._last_resume_t, -1e6)
        self.c._check_bios_obeys((0, 0), False)
        self.assertEqual([a["kind"] for a in self.c._alerts], ["fan_dropout"])


if __name__ == "__main__":
    unittest.main()
