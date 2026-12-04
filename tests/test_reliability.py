"""Reliability fixes: process priority, NVIDIA service error 1052, settings migration saved once.
Run: python -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import game_profiles as GP                      # noqa: E402
from sample_profiles import sample    # noqa: E402
from argus import nvservice                                # noqa: E402
from argus import priority                                 # noqa: E402
from argus import session_end                              # noqa: E402
from argus import settings_check as SC                     # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402


# ---- R1: process priority ---------------------------------------------------------
class Priority(unittest.TestCase):
    def test_dry_run_changes_nothing(self):
        self.assertFalse(priority.raise_priority())

    def test_real_call_raises_a_throwaway_process_to_above_normal(self):
        env = {k: v for k, v in os.environ.items() if k != "ARGUS_DRY_RUN"}
        code = ("import sys, psutil; sys.path.insert(0, sys.argv[1]); from argus import priority; "
                "ok = priority.raise_priority(); "
                "print(ok, psutil.Process().nice() == psutil.ABOVE_NORMAL_PRIORITY_CLASS)")
        out = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True, text=True, env=env,
                             timeout=30).stdout.strip()
        self.assertEqual(out, "True True")


# ---- R3: NVIDIA service "control not valid" (1052) -----------------------------------
class WinErr(Exception):
    def __init__(self, winerror):
        super().__init__(f"winerror {winerror}")
        self.winerror = winerror


class NvidiaStop(unittest.TestCase):
    def setUp(self):
        self.saved = (nvservice.win32serviceutil.StopService, nvservice._status, nvservice._nvidia_installer_running)
        self.calls = 0
        self.err = None

        def stop(_name):
            self.calls += 1
            if self.err is not None:
                raise self.err

        nvservice.win32serviceutil.StopService = stop
        nvservice._status = lambda: nvservice.win32service.SERVICE_RUNNING
        nvservice._nvidia_installer_running = lambda: False
        self.m = nvservice.NvidiaServiceManager(enabled=True)

    def tearDown(self):
        (nvservice.win32serviceutil.StopService, nvservice._status, nvservice._nvidia_installer_running) = self.saved

    def test_success_returns_true(self):
        self.assertTrue(self.m._stop())
        self.assertTrue(self.m._we_stopped)

    def test_1062_not_started_counts_as_stopped_and_stays_quiet(self):
        self.err = WinErr(1062)
        with self.assertNoLogs("argus", level="WARNING"):
            self.assertTrue(self.m._stop())

    def test_1052_is_one_info_line_not_a_traceback_and_backs_off(self):
        self.err = WinErr(1052)
        with self.assertLogs("argus", level="INFO") as cm:
            self.assertFalse(self.m._stop())
        self.assertEqual([r.levelname for r in cm.records], ["INFO"])
        self.assertIsNone(cm.records[0].exc_info)
        self.assertGreater(self.m._no_stop_until, time.monotonic() + 500)

    def test_after_1052_the_manager_does_not_retry_every_cycle(self):
        self.err = WinErr(1052)
        self.m._step()
        self.assertEqual(self.calls, 1)
        self.assertIn("will not let it stop", self.m.state)
        self.m._last_stop -= 1000                      # even once the 60 s re-stop guard has passed...
        self.m._step()
        self.m._step()
        self.assertEqual(self.calls, 1, "retried inside the backoff window")
        self.m._no_stop_until = 0                      # ...it tries again when the backoff has expired
        self.m._step()
        self.assertEqual(self.calls, 2)

    def test_other_errors_are_still_logged_with_a_traceback(self):
        self.err = WinErr(5)
        with self.assertLogs("argus", level="ERROR") as cm:
            self.assertFalse(self.m._stop())
        self.assertIsNotNone(cm.records[0].exc_info)

    def test_state_says_stopped_only_when_it_really_was(self):
        self.m._step()
        self.assertEqual(self.m.state, "stopped (GPU can sleep)")


# ---- R4: migration saved once, only real damage warns ---------------------------------
class Migration(unittest.TestCase):
    def test_only_additions(self):
        self.assertTrue(SC.only_additions({"a": 1}, {"a": 1, "b": 2}))
        self.assertTrue(SC.only_additions({"p": {"x": 1}}, {"p": {"x": 1, "y": 2}}))
        self.assertFalse(SC.only_additions({"a": 1}, {"a": 2}))
        self.assertFalse(SC.only_additions({"a": 1, "b": 2}, {"a": 1}))               # something removed
        self.assertFalse(SC.only_additions({"p": {"x": 1}}, {"p": {"x": 9, "y": 2}}))

    def defaults(self):
        return {"game_profiles": sample(), "game_cpu_max_pct": 100}

    def test_old_profiles_gaining_a_field_do_not_warn(self):
        old = sample()
        for p in old.values():
            del p["cpu_max_pct"]                        # a profile saved by the previous version
        with self.assertNoLogs("argus", level="WARNING"):
            s, changed = SC.sanitize({"game_profiles": old, "game_cpu_max_pct": 100}, self.defaults(), 5500, ())
        self.assertIn("game_profiles", changed)         # still reported as changed so it gets saved
        self.assertEqual(s["game_profiles"]["beta.exe"]["cpu_max_pct"], 100)

    def test_a_damaged_value_still_warns(self):
        with self.assertLogs("argus", level="WARNING") as cm:
            SC.sanitize({"game_profiles": sample(), "game_cpu_max_pct": "junk"}, self.defaults(), 5500, ())
        self.assertIn("game_cpu_max_pct", cm.output[0])

    def test_a_damaged_profile_value_still_warns(self):
        bad = sample()
        bad["beta.exe"]["target_c"] = 999               # out of range: clamped, which is a real change
        with self.assertLogs("argus", level="WARNING"):
            SC.sanitize({"game_profiles": bad, "game_cpu_max_pct": 100}, self.defaults(), 5500, ())


class PersistMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "settings.json")
        self.saved = []

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, s):
        self.saved.append(s)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(s, f)

    def write(self, d):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(d, f)

    def test_upgrade_is_saved_once_with_a_backup_of_the_old_file(self):
        old = {"mode": "auto"}
        self.write(old)
        new = {"mode": "auto", "game_cpu_max_pct": 100}
        self.assertTrue(SC.persist_migration(self.path, old, new, self.save))
        with open(self.path + ".bak", encoding="utf-8") as f:
            self.assertEqual(json.load(f), old)
        # next start reads the upgraded file: identical, so nothing more is written
        self.assertFalse(SC.persist_migration(self.path, new, new, self.save))
        self.assertEqual(len(self.saved), 1)

    def test_the_first_backup_is_never_overwritten(self):
        self.write({"v": 1})
        SC.persist_migration(self.path, {"v": 1}, {"v": 1, "a": 1}, self.save)
        SC.persist_migration(self.path, {"v": 1, "a": 1}, {"v": 1, "a": 1, "b": 2}, self.save)
        with open(self.path + ".bak", encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"v": 1})

    def test_no_file_or_unreadable_file_writes_nothing(self):
        self.assertFalse(SC.persist_migration(self.path, None, {"a": 1}, self.save))
        self.assertEqual(self.saved, [])
        self.assertFalse(os.path.exists(self.path + ".bak"))


# ---- R2: a CPU stall is not a sleep ---------------------------------------------------
class StallVsSleep(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.saved_c = (C.RESUME_GAP_S, C.RESUME_FALLBACK_S, C.RESUME_DEDUPE_S)
        C.RESUME_GAP_S, C.RESUME_FALLBACK_S, C.RESUME_DEDUPE_S = 0.3, 1.0, 0.5

    def tearDown(self):
        C.RESUME_GAP_S, C.RESUME_FALLBACK_S, C.RESUME_DEDUPE_S = self.saved_c
        super().tearDown()

    def running(self):
        c = self.start()
        c.resumes = []
        orig = c._on_resume
        c._on_resume = lambda gap: (c.resumes.append(gap), orig(gap))[1]
        return c

    @staticmethod
    def freeze(c, seconds):
        """Make the controller loop stall once, as if the CPU were starved."""
        orig = c._drain_commands

        def slow():
            c._drain_commands = orig
            time.sleep(seconds)
            orig()
        c._drain_commands = slow

    def test_a_short_stall_without_a_wake_event_is_logged_but_not_a_resume(self):
        c = self.running()
        with self.assertLogs("argus", level="INFO") as cm:
            self.freeze(c, 0.6)                       # over the 0.3 s log threshold, under the 1.0 s fallback
            self.wait(lambda: any("stalled" in m for m in cm.output), "stall was not logged")
        time.sleep(0.2)
        self.assertEqual(c.resumes, [], "a CPU stall was treated as a sleep")
        self.assertFalse(any("resumed" in m for m in cm.output))
        self.stop()

    def test_a_very_long_gap_counts_as_a_sleep_even_without_a_wake_event(self):
        c = self.running()
        self.freeze(c, 1.5)                           # over the 1.0 s fallback
        self.wait(lambda: len(c.resumes) == 1, "a long gap was not treated as a sleep")
        self.stop()

    def test_a_windows_wake_event_triggers_the_resume_without_any_stall(self):
        c = self.running()
        c.note_resume()
        self.wait(lambda: len(c.resumes) == 1, "the wake event did not trigger the resume")
        self.stop()

    def test_wake_event_plus_long_gap_is_one_resume_not_two(self):
        c = self.running()
        self.freeze(c, 1.5)
        time.sleep(0.2)
        c.note_resume()                               # the wake event arrives while the loop is still frozen
        self.wait(lambda: len(c.resumes) >= 1, "no resume")
        time.sleep(0.3)
        self.assertEqual(len(c.resumes), 1, c.resumes)
        self.stop()

    def test_a_second_wake_later_is_handled_again(self):
        c = self.running()
        c.note_resume()
        self.wait(lambda: len(c.resumes) == 1, "first resume missing")
        time.sleep(C.RESUME_DEDUPE_S + 0.2)
        c.note_resume()
        self.wait(lambda: len(c.resumes) == 2, "second resume missing")
        self.stop()


class SessionWatcherWake(unittest.TestCase):
    def test_power_broadcast_wake_events_reach_the_callback(self):
        import win32gui
        woke = []
        t = session_end.start(lambda: self.fail("on_end must not run"), on_resume=lambda: woke.append(1))
        self.assertTrue(t.ready.wait(5), "window never created")
        self.assertIsNotNone(t.hwnd)
        win32gui.SendMessage(t.hwnd, session_end.WM_POWERBROADCAST, 0x12, 0)    # resume automatic
        win32gui.SendMessage(t.hwnd, session_end.WM_POWERBROADCAST, 0x7, 0)     # resume from suspend
        win32gui.SendMessage(t.hwnd, session_end.WM_POWERBROADCAST, 0x4, 0)     # going to sleep: ignore
        win32gui.SendMessage(t.hwnd, session_end.WM_POWERBROADCAST, 0xA, 0)     # power status change: ignore
        self.assertEqual(woke, [1, 1])
        win32gui.PostMessage(t.hwnd, 0x0010, 0, 0)                               # WM_CLOSE: let the thread end


if __name__ == "__main__":
    unittest.main()
