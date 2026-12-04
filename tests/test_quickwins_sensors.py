"""PDH CPU clock reading (with WMI fallback) and clamping of glitchy GPU/CPU power and clock samples."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import sensors      # noqa: E402
from argus import sessions     # noqa: E402


class FakePdh:
    PDH_FMT_DOUBLE = 0x200

    def __init__(self, freq=2000.0, perf=150.0, fail_add=False, fail_read=False):
        self.freq, self.perf, self.fail_add, self.fail_read = freq, perf, fail_add, fail_read
        self.collects = 0
        self.closed = 0
        self.names = []

    def OpenQuery(self):
        return "q"

    def AddEnglishCounter(self, q, path):
        if self.fail_add:
            raise RuntimeError("no counter")
        self.names.append(path)
        return "perf" if "Performance" in path else "freq"

    def CollectQueryData(self, q):
        if self.fail_read:
            raise RuntimeError("collect failed")
        self.collects += 1

    def GetFormattedCounterValue(self, c, fmt):
        return (0, self.freq if c == "freq" else self.perf)

    def CloseQuery(self, q):
        self.closed += 1


def make_sensors():
    s = sensors.Sensors.__new__(sensors.Sensors)     # skip WMI connection
    s._wmi = None
    s._gpu = None
    s._nvml_next_try = 0.0
    s.gpu_name = None
    s._pdh = None
    s._pdh_state = 0
    s._pdh_primed = False
    s._pdh_fails = 0
    return s


class PdhCpuMhz(unittest.TestCase):
    def test_first_call_none_then_formula(self):
        fake = FakePdh(freq=2000.0, perf=150.0)
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", fake):
            self.assertIsNone(s.cpu_mhz())
            self.assertEqual(s.cpu_mhz(), 3000)
            fake.freq, fake.perf = 2994.0, 61.3
            self.assertEqual(s.cpu_mhz(), round(2994.0 * 61.3 / 100.0))
            self.assertEqual(fake.collects, 3)
            self.assertEqual(len(fake.names), 2)       # query opened once, two counters

    def test_failure_to_open_falls_back_to_wmi(self):
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", FakePdh(fail_add=True)), \
                mock.patch.object(s, "_cpu_mhz_wmi", return_value=1234) as w:
            self.assertEqual(s.cpu_mhz(), 1234)
            self.assertEqual(s.cpu_mhz(), 1234)
            self.assertEqual(w.call_count, 2)
            self.assertEqual(s._pdh_state, -1)

    def test_a_single_failed_sample_is_skipped_and_pdh_is_kept(self):
        # Seen in the real log: "A counter with a negative denominator value was detected" once, which used to
        # switch to the slow WMI reader for good.
        fake = FakePdh()
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", fake),                 mock.patch.object(s, "_cpu_mhz_wmi", return_value=999) as w:
            s.cpu_mhz()
            self.assertEqual(s.cpu_mhz(), 3000)
            fake.fail_read = True
            self.assertIsNone(s.cpu_mhz())             # this sample is skipped, no WMI call
            fake.fail_read = False
            self.assertEqual(s.cpu_mhz(), 3000)        # recovered on the next sample
            self.assertEqual(s._pdh_state, 1)
            self.assertEqual(fake.closed, 0)
            w.assert_not_called()

    def test_a_run_of_failures_falls_back_to_wmi_and_closes(self):
        fake = FakePdh()
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", fake),                 mock.patch.object(s, "_cpu_mhz_wmi", return_value=999):
            s.cpu_mhz()
            s.cpu_mhz()
            fake.fail_read = True
            for _ in range(sensors.Sensors.PDH_MAX_FAILS - 1):
                self.assertIsNone(s.cpu_mhz())
            self.assertEqual(s.cpu_mhz(), 999)          # the Nth failure in a row gives up on PDH
            self.assertEqual(s._pdh_state, -1)
            self.assertEqual(fake.closed, 1)
            fake.fail_read = False
            self.assertEqual(s.cpu_mhz(), 999)          # stays on WMI

    def test_a_good_sample_resets_the_failure_count(self):
        fake = FakePdh()
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", fake),                 mock.patch.object(s, "_cpu_mhz_wmi", return_value=999):
            s.cpu_mhz()
            s.cpu_mhz()
            for _ in range(3):                           # failures separated by good samples never add up
                fake.fail_read = True
                for _ in range(sensors.Sensors.PDH_MAX_FAILS - 1):
                    self.assertIsNone(s.cpu_mhz())
                fake.fail_read = False
                self.assertEqual(s.cpu_mhz(), 3000)
            self.assertEqual(s._pdh_state, 1)

    def test_missing_module_uses_wmi(self):
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", None), \
                mock.patch.object(s, "_cpu_mhz_wmi", return_value=1500):
            self.assertEqual(s.cpu_mhz(), 1500)

    def test_close_all_closes_query_but_close_does_not(self):
        fake = FakePdh()
        s = make_sensors()
        with mock.patch.object(sensors, "win32pdh", fake):
            s.cpu_mhz()
            s.close()
            self.assertEqual(fake.closed, 0)
            s.close_all()
            self.assertEqual(fake.closed, 1)


class GpuClamp(unittest.TestCase):
    def sens(self, **nv):
        s = make_sensors()
        s._gpu = object()
        m = mock.Mock()
        m.NVML_CLOCK_GRAPHICS = 0
        m.nvmlDeviceGetPowerUsage.return_value = nv.get("mw", 50000)
        m.nvmlDeviceGetClockInfo.return_value = nv.get("mhz", 2000)
        m.nvmlDeviceGetCurrentClocksEventReasons.return_value = 0
        m.nvmlDeviceGetUtilizationRates.return_value = mock.Mock(gpu=10)
        return s, mock.patch.object(sensors, "pynvml", m)

    def test_sane_values_pass(self):
        s, p = self.sens()
        with p:
            self.assertEqual(s.gpu_power(), 50.0)
            self.assertEqual(s.gpu_clock(), 2000.0)
            self.assertEqual(s.gpu_extra()[0], 50.0)

    def test_glitches_become_none(self):
        s, p = self.sens(mw=4685000, mhz=7980)
        with p:
            self.assertIsNone(s.gpu_power())
            self.assertIsNone(s.gpu_clock())
            self.assertIsNone(s.gpu_extra()[0])

    def test_zero_is_none(self):
        s, p = self.sens(mw=0, mhz=0)
        with p:
            self.assertIsNone(s.gpu_power())
            self.assertIsNone(s.gpu_clock())

    def test_boundaries_inclusive(self):
        s, p = self.sens(mw=400000, mhz=4000)
        with p:
            self.assertEqual(s.gpu_power(), 400.0)
            self.assertEqual(s.gpu_clock(), 4000.0)


class RecorderClamp(unittest.TestCase):
    def test_glitch_samples_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            r = sessions.SessionRecorder(d)
            r.start("Game")
            r.add(cpu=60, gpu=55, cpu_w=40, gpu_w=90, gpu_mhz=2000)
            r.add(cpu=61, gpu=56, cpu_w=999, gpu_w=4685, gpu_mhz=7980)
            r.add(cpu=62, gpu=57, cpu_w=45, gpu_w=100, gpu_mhz=2100)
            self.assertEqual(r.stats["gpu_w"].out()["max"], 100.0)
            self.assertEqual(r.stats["gpu_mhz"].out(0)["max"], 2100)
            self.assertEqual(r.stats["cpu_w"].out()["max"], 45.0)
            self.assertEqual(r.stats["gpu_w"].n, 2)
            self.assertEqual(r.stats["cpu"].n, 3)       # other fields of a glitch sample still count
            for row in r.timeline:
                self.assertTrue(row[5] is None or row[5] <= 400)
                self.assertTrue(row[6] is None or row[6] <= 400)
                self.assertTrue(row[8] is None or row[8] <= 4000)


if __name__ == "__main__":
    unittest.main()
