"""'Why is it hot?': the pure functions with fake snapshots, and the controller's thread with an injected
sampler (the real psutil path never runs in tests). Run: python -m unittest discover -s tests
"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import controller as C                          # noqa: E402
from argus import why_hot as W                             # noqa: E402
from test_controller import make                # noqa: E402


def snaps(rows, dt=2.0, ncpu=16):
    """rows: [(pid, name, share_percent_of_whole_cpu)] -> (snap1, snap2) taken `dt` s apart."""
    s1 = {pid: (name, 100.0) for pid, name, _ in rows}
    s2 = {pid: (name, 100.0 + share / 100.0 * dt * ncpu) for pid, name, share in rows}
    return s1, s2


class Pure(unittest.TestCase):
    def test_share_is_a_percentage_of_the_whole_machine(self):
        s1, s2 = snaps([(10, "MsMpEng.exe", 62), (11, "a.exe", 10)])
        top = W.top_processes(s1, s2, 16, 2.0, ignore_pids=())
        self.assertEqual([r["name"] for r in top], ["MsMpEng.exe", "a.exe"])
        self.assertAlmostEqual(top[0]["share"], 62, places=6)
        self.assertEqual(top[0]["advice"], "Windows Defender is scanning; this is temporary")

    def test_idle_argus_and_small_users_are_skipped_and_only_three_are_kept(self):
        s1, s2 = snaps([(0, "System Idle Process", 800), (5, "argus.exe", 30), (6, "pythonw.exe", 20),
                        (1, "a.exe", 40), (2, "b.exe", 30), (3, "c.exe", 20), (4, "d.exe", 10),
                        (7, "tiny.exe", 2.9)])
        top = W.top_processes(s1, s2, 16, 2.0, ignore_pids=(6,))
        self.assertEqual([r["name"] for r in top], ["a.exe", "b.exe", "c.exe"])
        more = W.top_processes(s1, s2, 16, 2.0, ignore_pids=(6,), n=10)
        self.assertEqual([r["name"] for r in more], ["a.exe", "b.exe", "c.exe", "d.exe"])   # tiny.exe is below 3%

    def test_own_process_is_ignored_by_default(self):
        s1, s2 = snaps([(os.getpid(), "pythonw.exe", 50), (1, "a.exe", 10)])
        self.assertEqual([r["name"] for r in W.top_processes(s1, s2, 16, 2.0)], ["a.exe"])

    def test_same_name_is_added_up_and_new_or_renamed_processes_are_skipped(self):
        s1 = {1: ("chrome.exe", 10.0), 2: ("chrome.exe", 10.0), 3: ("x.exe", 1.0)}
        s2 = {1: ("chrome.exe", 11.6), 2: ("chrome.exe", 11.6), 3: ("y.exe", 50.0), 4: ("new.exe", 99.0)}
        top = W.top_processes(s1, s2, 4, 2.0, ignore_pids=())
        self.assertEqual([r["name"] for r in top], ["chrome.exe"])
        self.assertAlmostEqual(top[0]["share"], 40.0)

    def test_degenerate_input_gives_nothing(self):
        for args in (({}, {}, 8, 2), ({1: ("a", 1)}, {1: ("a", 9)}, 8, 0), ({1: ("a", 1)}, {1: ("a", 9)}, 0, 2),
                     ({1: ("a", 5)}, {1: ("a", 1)}, 8, 2), (None, None, 8, 2)):
            self.assertEqual(W.top_processes(*args, ignore_pids=()), [])

    def test_advice_table(self):
        self.assertIn("Defender", W.advice_for("MpDefenderCoreService.exe"))
        for n in ("TiWorker.exe", "TrustedInstaller.exe", "WaaSMedicAgent.exe"):
            self.assertEqual(W.advice_for(n), "Windows Update is installing; this is temporary")
        for n in ("SearchIndexer.exe", "SearchProtocolHost.exe"):
            self.assertIn("indexing files", W.advice_for(n))
        self.assertIn("OneDrive", W.advice_for("OneDrive.exe"))
        for n in ("chrome.exe", "msedge.exe", "FIREFOX.EXE"):
            self.assertIn("closing heavy tabs", W.advice_for(n))
        for n in ("setup.exe", "ab12.tmp", "7zG.exe", "unpacker.exe", "MyAppInstaller.exe"):
            self.assertIn("installer or unpacker", W.advice_for(n), n)
        self.assertIn("closing it", W.advice_for("whatever.exe"))
        self.assertIn("closing it", W.advice_for(None))

    def test_formats(self):
        rows = [{"name": "MsMpEng.exe", "share": 62.4, "advice": "A"}, {"name": "b.exe", "share": 14.0, "advice": "B"}]
        self.assertEqual(W.format_log(rows), "MsMpEng.exe 62% (A), b.exe 14% (B)")
        self.assertEqual(W.format_report(rows), "Using the CPU right now: MsMpEng.exe (62%): A; b.exe (14%): B.")
        self.assertEqual(W.format_report([]), "")

    def test_measure_takes_two_snapshots_and_uses_the_clock(self):
        s1, s2 = snaps([(1, "a.exe", 50)])
        seq = iter([s1, s2])
        times = iter([10.0, 12.0])
        slept = []
        top = W.measure(lambda: next(seq), 16, sleep=slept.append, clock=lambda: next(times))
        self.assertEqual(slept, [W.INTERVAL_S])
        self.assertAlmostEqual(top[0]["share"], 50)


class Thread(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.n = 0
        self.n_lock = threading.Lock()
        self.gate = threading.Event()
        self.running = threading.Event()
        s1, s2 = snaps([(1, "MsMpEng.exe", 62), (2, "OneDrive.exe", 20)], ncpu=os.cpu_count() or 1)
        self.pair = [s1, s2]

        def sampler():
            self.running.set()
            self.gate.wait(5)
            with self.n_lock:
                self.n += 1
                return self.pair[(self.n - 1) % 2]
        self.gate.set()
        ticks = iter(range(0, 100000, 2))
        self.c._why_kw = {"sleep": lambda s: None, "clock": lambda: float(next(ticks))}
        self.c._why_sampler = sampler

    def join(self):
        t = self.c._why_thread
        self.assertIsNotNone(t)
        t.join(5)
        self.assertFalse(t.is_alive())

    def cap(self, mhz=3000):
        self.c._guard.update = lambda temp, now: mhz               # the guard decides to cap
        self.c._ema_cpu = 95.0

    def test_nothing_runs_in_dry_run_without_an_injected_sampler(self):
        c = make()
        called = []
        orig = W.sample_cpu_times
        W.sample_cpu_times = lambda: called.append(1) or {}
        try:
            c._why_hot_start(time.monotonic())
        finally:
            W.sample_cpu_times = orig
        self.assertEqual(called, [])
        self.assertIsNone(c._why_thread)

    def test_guard_capping_starts_a_daemon_thread_and_the_tick_raises_one_extra_alert(self):
        c = self.c
        self.cap()
        c._guard_step(time.monotonic())
        self.assertEqual([a["kind"] for a in c._alerts], ["heat_guard"])      # the immediate alert only
        self.join()
        self.assertTrue(c._why_thread.daemon)
        self.assertEqual(c._why_thread.name, "argus-why-hot")
        c._why_hot_poll()
        self.assertEqual([a["kind"] for a in c._alerts], ["heat_guard", "heat_guard_why"])
        why = c._alerts[-1]
        self.assertEqual(why["title"], "What is heating the CPU")
        self.assertIn("MsMpEng.exe (62%): Windows Defender is scanning; this is temporary", why["message"])
        self.assertIn("OneDrive.exe (20%)", why["message"])
        c._why_hot_poll()                                         # consumed: nothing more
        self.assertEqual(len(c._alerts), 2)

    def test_the_tick_never_waits_for_the_sampler(self):
        c = self.c
        self.gate.clear()                                         # the sampler blocks
        self.cap()
        t0 = time.monotonic()
        c._guard_step(t0)
        c._why_hot_poll()
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(self.running.wait(2))
        self.assertEqual([a["kind"] for a in c._alerts], ["heat_guard"])
        self.gate.set()
        self.join()

    def test_rate_limited_to_once_per_five_minutes(self):
        c = self.c
        t0 = time.monotonic()
        c._why_hot_start(t0)
        self.join()
        first = c._why_thread
        c._why_hot_start(t0 + C.WHY_HOT_EVERY_S - 1)
        self.assertIs(c._why_thread, first)                       # too soon
        c._why_hot_start(t0 + C.WHY_HOT_EVERY_S + 1)
        self.assertIsNot(c._why_thread, first)                    # allowed again
        self.join()
        self.assertEqual(C.WHY_HOT_EVERY_S, 300)

    def test_only_one_thread_at_a_time(self):
        c = self.c
        self.gate.clear()
        c._why_hot_start(0.0)
        first = c._why_thread
        self.assertTrue(self.running.wait(2))
        c._why_hot_start(10_000.0)
        self.assertIs(c._why_thread, first)
        self.gate.set()
        self.join()

    def test_a_failing_sampler_is_logged_and_leaves_no_result(self):
        c = self.c

        def boom():
            raise RuntimeError("access denied")
        c._why_sampler = boom
        c._why_hot_start(0.0)
        self.join()
        self.assertIsNone(c._why_result)
        c._why_hot_poll()
        self.assertEqual(c._alerts, [])

    def test_quiet_machine_raises_nothing(self):
        c = self.c
        c._why_sampler = lambda: {1: ("a.exe", 5.0)}
        c._why_hot_start(0.0)
        self.join()
        c._why_hot_poll()
        self.assertEqual(c._alerts, [])

    def test_info_log_line_names_the_busy_programs(self):
        c = self.c
        with self.assertLogs("argus", level="INFO") as cm:
            c._why_hot_start(0.0)
            self.join()
        self.assertTrue(any("heat guard: CPU busy with: MsMpEng.exe 62% (Windows Defender is scanning; "
                            "this is temporary), OneDrive.exe 20%" in m for m in cm.output), cm.output)

    def test_an_already_capped_cpu_does_not_start_another_sampling(self):
        c = self.c
        self.cap(2800)
        c._cap_now = c._want_cap = 3000                           # already capped: not the first cap
        c._guard_step(time.monotonic())
        self.assertIsNone(c._why_thread)

    def test_alert_kind_is_registered(self):
        from argus import alerts
        self.assertIn("heat_guard_why", alerts.KINDS)


if __name__ == "__main__":
    unittest.main()
