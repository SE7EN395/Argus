"""FastSensors: retrying / re-initialising the AMD CPU sensor after it was dropped (fakes only)."""
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import sensors      # noqa: E402


class FakeAmd:
    checks = {"fake": 1}

    def __init__(self, results=None):
        self.results = list(results or [])
        self.closed = False

    def read(self):
        if self.results:
            r = self.results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return {"temp": 80.0, "ppt": 40.0}

    def close(self):
        self.closed = True


class FakeBase:
    def __init__(self):
        self.n = 0

    def cpu_temp(self):
        self.n += 1
        return 60.0 + self.n

    def cpu_mhz(self):
        return 3000.0

    def close(self):
        pass

    def close_all(self):
        pass


def make(factory):
    """FastSensors with a fake clock (list cell) and a fake AMD factory (callable returning FakeAmd or raising)."""
    fs = sensors.FastSensors()
    clock = [1000.0]
    fs._clock = lambda: clock[0]
    fs._make_amd = factory
    return fs, clock


class Retry(unittest.TestCase):
    def drop(self, fs, base):
        """Drive one _read_cpu+_service_amd round in which the current AMD raises."""
        amd = FakeAmd([RuntimeError("gone")])
        fs._set(cpu_source="AMD")
        with self.assertLogs("argus", level="DEBUG"):
            out = fs._read_cpu(amd, base)
            out = fs._service_amd(amd, out)
        self.assertIsNone(out)
        return amd

    def test_retry_intervals_and_quiet_failures(self):
        attempts = []

        def factory():
            attempts.append(clock[0])
            raise RuntimeError("no driver")

        fs, clock = make(factory)
        base = FakeBase()
        t0 = clock[0]
        self.drop(fs, base)
        amd = None
        info_lines = []
        with self.assertLogs("argus", level="DEBUG") as cm:
            for _ in range(400):                    # 0.5 s steps = 200 s
                clock[0] += 0.5
                prev = amd
                amd = fs._read_cpu(amd, base)
                amd = fs._service_amd(prev, amd)
            info_lines = [r for r in cm.records if r.levelname == "INFO"]
        # first retry ~20 s after the drop, then every 45 s
        self.assertEqual([round(a - t0, 1) for a in attempts], [20.0, 65.0, 110.0, 155.0, 200.0][:len(attempts)])
        self.assertGreaterEqual(len(attempts), 4)
        self.assertEqual(len(info_lines), 1)       # only the first failure after the drop is INFO
        self.assertEqual(fs.get()["cpu_source"], "ACPI")

    def test_no_attempt_before_the_interval(self):
        attempts = []
        fs, clock = make(lambda: attempts.append(1) or (_ for _ in ()).throw(RuntimeError("x")))
        base = FakeBase()
        self.drop(fs, base)
        clock[0] += fs.AMD_FIRST_RETRY_S - 0.1
        self.assertIsNone(fs._service_amd(None, None))
        self.assertEqual(attempts, [])

    def test_success_switches_back_logs_once_and_resets_none_gap(self):
        new = FakeAmd()
        fs, clock = make(lambda: new)
        base = FakeBase()
        self.drop(fs, base)
        fs._amd_none_t = 5.0                       # stale gap marker must be reset
        clock[0] += fs.AMD_FIRST_RETRY_S + 1
        with self.assertLogs("argus", level="INFO") as cm:
            amd = fs._service_amd(None, None)
            amd2 = fs._service_amd(amd, amd)       # next iteration: no second log
        self.assertIs(amd, new)
        self.assertIs(amd2, new)
        recovered = [r for r in cm.records if "CPU sensor recovered: AMD Ryzen Master SDK" in r.getMessage()]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(len(cm.records), 1)
        st = fs.get()
        self.assertEqual(st["cpu_source"], "AMD")
        self.assertEqual(st["cpu"], 80.0)          # first AMD sample published promptly
        self.assertEqual(st["ppt"], 40.0)
        self.assertIsNone(fs._amd_none_t)
        self.assertIsNone(fs._next_retry)

    def test_start_failure_is_retried(self):
        results = [RuntimeError("boom"), FakeAmd()]

        def factory():
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        fs, clock = make(factory)
        with self.assertLogs("argus", level="WARNING"):
            amd = fs._try_amd("start")
        self.assertIsNone(amd)
        self.assertEqual(fs.get()["cpu_source"], "ACPI")
        self.assertIsNone(fs._service_amd(None, None))
        clock[0] += fs.AMD_FIRST_RETRY_S + 0.1
        self.assertIsNotNone(fs._service_amd(None, None))
        self.assertEqual(fs.get()["cpu_source"], "AMD")


class Reinit(unittest.TestCase):
    def test_reinit_recreates_immediately_even_when_healthy(self):
        old, new = FakeAmd(), FakeAmd()
        fs, clock = make(lambda: new)
        fs.request_reinit()
        with self.assertLogs("argus", level="INFO") as cm:
            out = fs._service_amd(old, old)
        self.assertIs(out, new)
        self.assertTrue(old.closed)
        self.assertEqual(fs.get()["cpu_source"], "AMD")
        self.assertEqual([r.getMessage() for r in cm.records], ["CPU sensor re-initialised after resume"])
        self.assertFalse(fs._reinit_evt.is_set())
        self.assertIs(fs._service_amd(new, new), new)       # one request, one re-create

    def test_reinit_failure_falls_back_then_retries(self):
        results = [RuntimeError("still waking"), FakeAmd()]

        def factory():
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        fs, clock = make(factory)
        old = FakeAmd()
        fs.request_reinit()
        with self.assertLogs("argus", level="INFO"):
            out = fs._service_amd(old, old)
        self.assertIsNone(out)
        self.assertTrue(old.closed)
        self.assertEqual(fs.get()["cpu_source"], "ACPI")
        self.assertIsNone(fs._service_amd(None, None))       # not yet
        clock[0] += fs.AMD_FIRST_RETRY_S + 0.1
        with self.assertLogs("argus", level="INFO"):
            out = fs._service_amd(None, None)
        self.assertIsNotNone(out)
        self.assertEqual(fs.get()["cpu_source"], "AMD")

    def test_reinit_never_raises(self):
        fs, clock = make(lambda: FakeAmd())

        class Bad(FakeAmd):
            def close(self):
                raise OSError("close failed")

        fs.request_reinit()
        self.assertIsNotNone(fs._service_amd(Bad(), Bad()))

    def test_request_reinit_is_callable_from_any_thread(self):
        fs, _ = make(lambda: FakeAmd())
        t = threading.Thread(target=fs.request_reinit)
        t.start()
        t.join(1)
        self.assertTrue(fs._reinit_evt.is_set())


class Threaded(unittest.TestCase):
    """run() with the hardware pieces faked."""

    def start(self, factory):
        fs = sensors.FastSensors()
        fs._make_amd = factory
        fs.ACPI_PERIOD_S = 0.02
        fs.AMD_FIRST_RETRY_S = 0.1
        fs.AMD_RETRY_S = 0.1
        self.patches = [mock.patch.object(sensors, "pythoncom", mock.Mock()),
                        mock.patch.object(sensors, "Sensors", FakeBase),
                        mock.patch.object(sensors, "GpuPowerState", side_effect=RuntimeError("none"))]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])
        self.fs = fs
        fs.start()
        self.assertTrue(fs.ready.wait(3))
        self.addCleanup(fs.stop)
        return fs

    def wait_for(self, cond, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.01)
        return False

    def test_acpi_keeps_flowing_during_a_slow_init(self):
        gate = threading.Event()
        entered = threading.Event()
        n = [0]

        def factory():
            n[0] += 1
            if n[0] == 1:
                raise RuntimeError("start fail")      # start on ACPI
            entered.set()
            gate.wait(5)                              # slow init
            raise RuntimeError("never mind")

        fs = self.start(factory)
        self.assertTrue(entered.wait(3))              # a retry is now blocked inside the factory
        t1 = fs.get()["cpu_t"]
        time.sleep(0.15)
        t2 = fs.get()["cpu_t"]
        self.assertGreater(t1, 0.0)
        # The thread is blocked in init, so cpu_t cannot advance now; the sample published just before the
        # attempt (ACPI was read first in that iteration) must be recent.
        self.assertLess(time.monotonic() - t1, 0.5)
        self.assertEqual(t1, t2)
        gate.set()
        self.assertTrue(self.wait_for(lambda: fs.get()["cpu_t"] > t2))     # and flows again afterwards
        self.assertEqual(fs.get()["cpu_source"], "ACPI")
        self.assertIsNone(fs.get()["ppt"])

    def test_recovers_in_thread(self):
        n = [0]
        new = FakeAmd()

        def factory():
            n[0] += 1
            if n[0] < 3:
                raise RuntimeError("down")
            return new

        fs = self.start(factory)
        self.assertTrue(self.wait_for(lambda: fs.get()["cpu_source"] == "AMD"))
        self.assertTrue(self.wait_for(lambda: fs.get()["ppt"] == 40.0))

    def test_stop_with_retry_pending(self):
        def factory():
            raise RuntimeError("down")

        fs = self.start(factory)
        fs.AMD_FIRST_RETRY_S = fs.AMD_RETRY_S = 3600.0
        fs._next_retry = fs._clock() + 3600.0
        t0 = time.monotonic()
        fs.stop()
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertFalse(fs.is_alive())

    def test_reinit_in_thread(self):
        made = []

        def factory():
            a = FakeAmd()
            made.append(a)
            return a

        fs = self.start(factory)
        self.assertEqual(len(made), 1)
        fs.request_reinit()
        self.assertTrue(self.wait_for(lambda: len(made) == 2))
        self.assertTrue(made[0].closed)
        self.assertEqual(fs.get()["cpu_source"], "AMD")


class FakeZone:
    Name = "\\_TZ.THRM"
    HighPrecisionTemperature = 3231          # 49.95 C


class FakeWmi:
    def __init__(self):
        self.broken = False

    def ExecQuery(self, wql):
        if self.broken:
            raise OSError("query failed")
        return [FakeZone()] if "ThermalZone" in wql else []


def failing_then(n, result):
    calls = []

    def connect(*a):
        calls.append(1)
        if len(calls) <= n:
            raise OSError("Not enough memory resources")
        return result
    return connect, calls


class WmiRecovery(unittest.TestCase):
    """A WMI connection that cannot be made, or goes bad, is retried; no temperature is made up meanwhile."""

    def sensor(self, connect, retry=0.0):
        for p in (mock.patch.object(sensors.win32com.client, "GetObject", side_effect=connect),
                  mock.patch.object(sensors.Sensors, "WMI_RETRY_S", retry)):
            p.start()
            self.addCleanup(p.stop)
        return sensors.Sensors()

    def test_creating_the_sensors_does_not_connect(self):
        connect, calls = failing_then(99, None)
        self.sensor(connect)
        self.assertEqual(calls, [])

    def test_a_failed_connection_gives_no_reading_and_is_retried(self):
        connect, calls = failing_then(2, FakeWmi())
        s = self.sensor(connect)
        self.assertIsNone(s.cpu_temp())
        self.assertIsNone(s.cpu_temp())
        self.assertEqual(s.cpu_temp(), 50.0)
        self.assertEqual(len(calls), 3)

    def test_attempts_are_spaced_out(self):
        connect, calls = failing_then(99, None)
        s = self.sensor(connect, retry=3600.0)
        for _ in range(5):
            self.assertIsNone(s.cpu_temp())
        self.assertEqual(len(calls), 1)

    def test_a_connection_that_goes_bad_is_replaced_after_a_run_of_failures(self):
        bad, good = FakeWmi(), FakeWmi()
        made = [bad, good]
        s = self.sensor(lambda *a: made.pop(0))
        self.assertEqual(s.cpu_temp(), 50.0)
        bad.broken = True
        for _ in range(sensors.Sensors.WMI_MAX_FAILS):
            with self.assertRaises(OSError):
                s.cpu_temp()
        self.assertEqual(s.cpu_temp(), 50.0)
        self.assertIs(s._wmi, good)

    def test_one_bad_query_keeps_the_connection(self):
        wmi = FakeWmi()
        s = self.sensor(lambda *a: wmi)
        s.cpu_temp()
        wmi.broken = True
        with self.assertRaises(OSError):
            s.cpu_temp()
        wmi.broken = False
        self.assertEqual(s.cpu_temp(), 50.0)
        self.assertIs(s._wmi, wmi)

    def test_the_sensor_thread_survives_and_reads_once_wmi_answers(self):
        connect, _ = failing_then(3, FakeWmi())
        fs = sensors.FastSensors()
        fs.use_amd = False
        fs.ACPI_PERIOD_S = 0.02
        for p in (mock.patch.object(sensors, "pythoncom", mock.Mock()),
                  mock.patch.object(sensors, "win32pdh", None),
                  mock.patch.object(sensors, "GpuPowerState", side_effect=sensors.NoNvidiaGpu("none")),
                  mock.patch.object(sensors.win32com.client, "GetObject", side_effect=connect),
                  mock.patch.object(sensors.Sensors, "WMI_RETRY_S", 0.05)):
            p.start()
            self.addCleanup(p.stop)
        fs.start()
        self.addCleanup(fs.stop)
        self.assertTrue(fs.ready.wait(3))
        end = time.monotonic() + 3
        while fs.get()["cpu"] is None and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(fs.get()["cpu"], 50.0)
        self.assertTrue(fs.is_alive())


class GpuStateRetry(unittest.TestCase):
    def start_gps(self, error):
        fs = sensors.FastSensors()
        fs._clock = lambda: 100.0
        with mock.patch.object(sensors, "GpuPowerState", side_effect=error):
            self.assertIsNone(fs._start_gps())
        return fs

    def test_a_failed_check_is_tried_again(self):
        self.assertEqual(self.start_gps(OSError("WMI"))._gps_next_try, 100.0 + sensors.FastSensors.GPS_RETRY_S)

    def test_a_pc_without_an_nvidia_gpu_is_not_asked_again(self):
        self.assertIsNone(self.start_gps(sensors.NoNvidiaGpu("none"))._gps_next_try)

    def test_the_thread_picks_the_check_up_later(self):
        class State:
            def awake(self):
                return False

        fs = sensors.FastSensors()
        fs.use_amd = False
        fs.watch_gpu = True
        fs.ACPI_PERIOD_S = fs.GPU_PASSIVE_PERIOD_S = 0.02
        fs.GPS_RETRY_S = 0.05
        for p in (mock.patch.object(sensors, "pythoncom", mock.Mock()),
                  mock.patch.object(sensors, "Sensors", mock.Mock(return_value=mock.Mock(
                      cpu_temp=lambda: 50.0, cpu_mhz=lambda: None, base_mhz=None, gpu_temp=lambda: None))),
                  mock.patch.object(sensors, "GpuPowerState", side_effect=[OSError("WMI"), State()])):
            p.start()
            self.addCleanup(p.stop)
        fs.start()
        self.addCleanup(fs.stop)
        end = time.monotonic() + 3
        while fs.get()["gpu_awake"] is not False and time.monotonic() < end:
            time.sleep(0.01)
        self.assertIs(fs.get()["gpu_awake"], False)


if __name__ == "__main__":
    unittest.main()
