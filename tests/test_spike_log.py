"""The temperature/power recorder used to diagnose 'spike when I open Argus'.
Run: python -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus.spike_log import SpikeLog  # noqa: E402


def st(t, cpu, ppt=15.0, mhz=1800):
    return {"t": t, "cpu": cpu, "ppt": ppt, "cpu_mhz": mhz}


class Feed:
    def __init__(self, visible=False):
        self.s = SpikeLog()
        self.now = 0.0
        self.t = 0
        self.visible = visible
        self.lines = []

    def tick(self, cpu, ppt=15.0, mhz=1800, dt=0.5, visible=None):
        self.now += dt
        self.t += 1
        if visible is not None:
            self.visible = visible
        self.lines += self.s.update(self.now, st(self.t, cpu, ppt, mhz), self.visible)


class Tests(unittest.TestCase):
    def test_steady_temperature_logs_nothing(self):
        f = Feed()
        for _ in range(60):
            f.tick(52.0)
        self.assertEqual(f.lines, [])

    def test_a_quick_jump_is_logged_once_with_power_and_window_state(self):
        f = Feed(visible=True)
        for _ in range(6):
            f.tick(50.0, ppt=15)
        f.tick(75.0, ppt=38, mhz=4400)
        f.tick(96.0, ppt=41, mhz=4500)
        f.tick(97.0, ppt=41, mhz=4500)
        for _ in range(8):
            f.tick(70.0, ppt=25, mhz=3000)
        jumps = [l for l in f.lines if l.startswith("temp jump")]
        self.assertEqual(len(jumps), 1)
        self.assertIn("HOT", jumps[0])
        self.assertIn("cpu 50.0 -> peak 97.0 C", jumps[0])
        self.assertIn("ppt 15.0 -> max 41.0 W", jumps[0])
        self.assertIn("clock max 4500 MHz", jumps[0])
        self.assertIn("window=visible", jumps[0])

    def test_a_jump_without_power_behind_it_shows_flat_watts(self):
        f = Feed()
        for _ in range(6):
            f.tick(50.0, ppt=15.0)
        f.tick(88.0, ppt=15.5)
        for _ in range(8):
            f.tick(60.0, ppt=15.2)
        jump = [l for l in f.lines if l.startswith("temp jump")][0]
        self.assertNotIn("HOT", jump)
        self.assertIn("peak 88.0 C", jump)
        self.assertIn("ppt 15.0 -> max 15.5 W", jump)
        self.assertIn("window=hidden", jump)

    def test_slow_rise_is_not_a_jump(self):
        f = Feed()
        cpu = 40.0
        for _ in range(80):
            cpu += 1.0                  # 2 C per second: 6 C in 3 s, under the 12 C threshold
            f.tick(cpu)
        self.assertEqual([l for l in f.lines if l.startswith("temp jump")], [])

    def test_jump_lines_are_rate_limited(self):
        f = Feed()
        for _ in range(6):
            f.tick(50.0)
        f.tick(90.0)
        for _ in range(8):
            f.tick(50.0)
        f.tick(90.0)                    # within QUIET_S of the first one
        for _ in range(8):
            f.tick(50.0)
        self.assertEqual(len([l for l in f.lines if l.startswith("temp jump")]), 1)

    def test_show_and_hide_are_logged_and_summarised_after_ten_seconds(self):
        f = Feed(visible=False)
        for _ in range(4):
            f.tick(50.0, ppt=15, mhz=1700)
        f.tick(52.0, ppt=16, mhz=1800, visible=True)
        for cpu, ppt, mhz in ((60, 25, 3000), (70, 35, 4400), (66, 30, 4300)):
            f.tick(cpu, ppt, mhz)
        for _ in range(24):
            f.tick(58.0, ppt=18, mhz=2500)
        self.assertTrue(any(l.startswith("window shown: cpu=52.0") for l in f.lines))
        summary = [l for l in f.lines if l.startswith("after window shown")]
        self.assertEqual(len(summary), 1)
        self.assertIn("max 70.0 C", summary[0])
        self.assertIn("max 35.0 W", summary[0])
        self.assertIn("max 4400 MHz", summary[0])
        f.tick(55.0, visible=False)
        self.assertTrue(any(l.startswith("window hidden") for l in f.lines))

    def test_summary_notes_when_the_window_was_hidden_again(self):
        f = Feed(visible=False)
        f.tick(50.0)
        f.tick(50.0, visible=True)
        f.tick(50.0, visible=False)
        for _ in range(24):
            f.tick(50.0)
        self.assertTrue(any("hidden again" in l for l in f.lines if l.startswith("after window shown")))

    def test_garbage_input_never_raises(self):
        s = SpikeLog()
        for bad in (None, {}, {"t": 1}, {"t": 2, "cpu": "x"}, {"t": 3, "cpu": None, "ppt": None}):
            self.assertEqual(s.update(1.0, bad, True) or [], s.update(1.0, bad, True) or [])
        self.assertIsInstance(s.update(2.0, None, False), list)

    def test_missing_power_and_clock_are_printed_as_question_marks(self):
        f = Feed()
        for _ in range(6):
            f.tick(50.0, ppt=None, mhz=None)
        f.tick(80.0, ppt=None, mhz=None)
        for _ in range(8):
            f.tick(55.0, ppt=None, mhz=None)
        jump = [l for l in f.lines if l.startswith("temp jump")][0]
        self.assertIn("ppt ? -> max ? W", jump)
        self.assertIn("clock max ? MHz", jump)


if __name__ == "__main__":
    unittest.main()
