"""Audit fixes in the app-side modules: game-root scan at boot, AMD->ACPI fallback, hotkey backoff, FPS stop
and process-name safety. Run: python -m unittest discover -s tests
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import fps as F          # noqa: E402
from argus import games             # noqa: E402
from argus import hotkey            # noqa: E402
from argus import sensors           # noqa: E402


class GameRoots(unittest.TestCase):
    def test_first_roots_call_scans_even_right_after_boot(self):
        d = games.GameDetector()
        with mock.patch.object(games.time, "monotonic", return_value=5.0), \
             mock.patch.object(games, "_steam_libraries", return_value=[]) as steam, \
             mock.patch.object(games, "_installed_game_dirs", return_value=[]):
            d.roots()
            self.assertEqual(steam.call_count, 1)         # scanned immediately, not after 5 minutes
            d.roots()
            self.assertEqual(steam.call_count, 1)         # and then cached
            d.configure(extra_dirs=[])
            d.roots()
            self.assertEqual(steam.call_count, 2)         # configure() forces a rescan, also early after boot


class FakeAmd:
    def __init__(self, results):
        self.results, self.closed = list(results), False

    def read(self):
        r = self.results.pop(0) if self.results else None
        if isinstance(r, Exception):
            raise r
        return r

    def close(self):
        self.closed = True


class FakeBase:
    def cpu_temp(self):
        return 61.0


class AmdFallback(unittest.TestCase):
    def test_keeps_amd_through_a_brief_gap(self):
        fs = sensors.FastSensors()
        amd = FakeAmd([None, {"temp": 70.0, "ppt": 30.0}])
        self.assertIs(fs._read_cpu(amd, FakeBase()), amd)
        self.assertIs(fs._read_cpu(amd, FakeBase()), amd)
        self.assertEqual(fs.get()["cpu"], 70.0)

    def test_falls_back_to_acpi_after_a_few_seconds_of_nothing(self):
        fs = sensors.FastSensors()
        amd = FakeAmd([])
        clock = [100.0]
        with mock.patch.object(sensors.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertIs(fs._read_cpu(amd, FakeBase()), amd)
            clock[0] += fs.AMD_STALE_S + 0.5
            self.assertIsNone(fs._read_cpu(amd, FakeBase()))
        st = fs.get()
        self.assertEqual(st["cpu_source"], "ACPI")
        self.assertEqual(st["cpu"], 61.0)
        self.assertTrue(amd.closed)

    def test_exception_falls_back_immediately(self):
        fs = sensors.FastSensors()
        with self.assertLogs("argus", level="ERROR"):
            self.assertIsNone(fs._read_cpu(FakeAmd([RuntimeError("boom")]), FakeBase()))
        self.assertEqual(fs.get()["cpu_source"], "ACPI")


class HotkeyBackoff(unittest.TestCase):
    def test_backoff_grows_and_is_capped(self):
        vals = [hotkey.backoff_s(n) for n in range(1, 12)]
        self.assertEqual(vals, sorted(vals))
        self.assertGreater(vals[0], 0)
        self.assertLessEqual(vals[-1], 5.0)


class FpsStopAndNames(unittest.TestCase):
    def test_names_starting_with_dash_are_not_passed_to_presentmon(self):
        self.assertEqual(F.safe_names({"Game.exe", "--stop_existing_session", "-x.exe", ""}), ("game.exe",))
        spawned = []
        m = F.FpsMeter(exe="pm.exe", spawn=lambda exe, names: spawned.append(names))
        m.follow({"--output_file", "-h"})
        self.assertEqual(spawned, [])

    def test_stop_does_not_wait_for_a_slow_process(self):
        class Slow:
            terminated = False

            def __init__(self):
                self.stdout = iter(())
                self.released = threading.Event()

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                self.released.wait(5)          # a PresentMon that takes long to exit
                return 0

            def kill(self):
                pass

        p = Slow()
        m = F.FpsMeter(exe="pm.exe", spawn=lambda exe, names: p)
        m.follow({"game.exe"})
        t0 = time.monotonic()
        m.stop()
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(p.terminated)
        p.released.set()
        m._wait_cleanup(2)


if __name__ == "__main__":
    unittest.main()
