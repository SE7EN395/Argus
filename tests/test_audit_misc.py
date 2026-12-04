"""Audit fixes: NVIDIA crash recovery, session file robustness, CSV safety, settings backups,
sensor alert, GPU curve helpers. Nothing here touches real services or processes."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

os.environ["ARGUS_DRY_RUN"] = "1"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from argus import alerts  # noqa: E402
from argus import nvservice  # noqa: E402
from argus import sessions  # noqa: E402
from argus import settings_check  # noqa: E402

RUNNING, STOPPED = nvservice.win32service.SERVICE_RUNNING, nvservice.win32service.SERVICE_STOPPED


class NvidiaMarker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.status = RUNNING
        self.started = 0

        def start(_n):
            self.started += 1
            self.status = RUNNING

        def stop(_n):
            self.status = STOPPED

        for p in (mock.patch.object(nvservice, "_status", lambda: self.status),
                  mock.patch.object(nvservice.win32serviceutil, "StartService", start),
                  mock.patch.object(nvservice.win32serviceutil, "StopService", stop)):
            p.start()
            self.addCleanup(p.stop)
        self.m = nvservice.NvidiaServiceManager(enabled=True, state_dir=self.tmp.name)
        self.marker = os.path.join(self.tmp.name, nvservice.NvidiaServiceManager.MARKER_NAME)

    def test_marker_written_on_stop_removed_on_start(self):
        self.assertTrue(self.m._stop())
        self.assertTrue(os.path.exists(self.marker))
        self.m._start("test")
        self.assertFalse(os.path.exists(self.marker))

    def test_recover_after_crash_starts_service(self):
        open(self.marker, "w").close()
        self.status = STOPPED
        self.m._recover()
        self.assertEqual(self.started, 1)
        self.assertFalse(os.path.exists(self.marker))

    def test_recover_with_service_running_just_clears_marker(self):
        open(self.marker, "w").close()
        self.m._recover()
        self.assertEqual(self.started, 0)
        self.assertFalse(os.path.exists(self.marker))

    def test_no_marker_no_start(self):
        self.status = STOPPED
        self.m._recover()
        self.assertEqual(self.started, 0)

    def test_dry_run_default_has_no_marker_path(self):
        self.assertIsNone(nvservice.NvidiaServiceManager(enabled=True)._marker)


def _summary(**kw):
    sm = {"game": "G", "start": "2026-01-01T10:00:00", "duration_s": 60}
    sm.update(kw)
    return sm


class SessionFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def _write(self, name, obj):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj))
        return p

    def test_finish_is_atomic_and_leaves_no_tmp(self):
        rec = sessions.SessionRecorder(self.d)
        rec.start("Game")
        rec.mono0 -= 100
        rec.add(cpu=50, gpu=40)
        path = rec.finish()
        self.assertTrue(path and os.path.exists(path))
        self.assertEqual([n for n in os.listdir(self.d) if n.endswith(".tmp")], [])
        self.assertIn("cpu", sessions.load(path)["summary"])

    def test_missing_keys_get_defaults(self):
        p = self._write("a.json", {"summary": _summary()})
        sm = sessions.load(p)["summary"]
        self.assertIsNone(sm["cpu"]["max"])
        self.assertIsNone(sm["gpu_w"]["avg"])
        self.assertEqual(sm["pct"], {})
        self.assertEqual(sm["alerts"], 0)
        self.assertEqual(sessions.load(p)["timeline"], [])

    def test_list_skips_malformed_and_fills_defaults(self):
        self._write("1.json", {"summary": _summary()})
        self._write("2.json", {"summary": "nope"})
        self._write("3.json", "not json{")
        self._write("4.json", [1, 2])
        self._write("5.json", {"summary": _summary(cpu=5, pct=None)})
        items = sessions.list_sessions(self.d)
        self.assertEqual(sorted(os.path.basename(p) for p, _ in items), ["1.json", "5.json"])
        sm = dict(items)[os.path.join(self.d, "5.json")]
        self.assertEqual(sm["cpu"], {"avg": None, "max": None})
        self.assertEqual(sm["pct"], {})

    def test_csv_neutralises_formulas_but_not_numbers(self):
        p = self._write("s.json", {"summary": _summary(), "timeline_cols": ["t", "=bad", "x"],
                                   "timeline": [[1, "=HYPERLINK(1)", -5], [2, "@a", "+1"], [3, "ok", None]]})
        out = sessions.export_csv(p, os.path.join(self.d, "out"))
        with open(out, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], "t,'=bad,x")
        self.assertEqual(lines[1], "1,'=HYPERLINK(1),-5")
        self.assertEqual(lines[2], "2,'@a,'+1")
        self.assertEqual(lines[3], "3,ok,")


class SettingsBackups(unittest.TestCase):
    def test_timestamped_backups_when_values_dropped_and_capped(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            for i in range(8):
                with open(path, "w") as f:
                    f.write(json.dumps({"mode": f"hand{i}"}))
                self.assertTrue(settings_check.persist_migration(path, {"mode": f"hand{i}"}, {"mode": "bios"},
                                                                 lambda c: None))
            stamped = [n for n in os.listdir(d) if n.endswith(".bak") and n != "settings.json.bak"]
            self.assertEqual(len(stamped), settings_check.MAX_BACKUPS)
            self.assertTrue(os.path.exists(path + ".bak"))

    def test_pure_additions_make_no_timestamped_backup(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            with open(path, "w") as f:
                f.write("{}")
            self.assertTrue(settings_check.persist_migration(path, {"a": 1}, {"a": 1, "b": 2}, lambda c: None))
            self.assertEqual(sorted(os.listdir(d)), ["settings.json", "settings.json.bak"])


class SensorAlert(unittest.TestCase):
    def _run(self, seq):
        clock = [1000.0]
        fired = []
        with mock.patch.object(alerts.time, "monotonic", lambda: clock[0]):
            m = alerts.AlertMonitor()
            for cpu, ctl in seq:
                clock[0] += 1
                fired += m.check(cpu=cpu, controlling=ctl)
        return [a["kind"] for a in fired]

    def test_fires_even_after_controlling_drops(self):
        self.assertEqual(self._run([(None, i < 3) for i in range(12)]), ["sensor"])

    def test_not_while_never_controlling(self):
        self.assertEqual(self._run([(None, False)] * 40), [])

    def test_reading_returning_resets(self):
        self.assertEqual(self._run([(None if i % 4 else 60, True) for i in range(20)]), [])


class GpuCurves(unittest.TestCase):
    def setUp(self):
        from argus import gpu_curves
        self.g = gpu_curves
        self.addCleanup(setattr, gpu_curves, "_ab_ours", False)

    def test_absolute_system32_tools(self):
        self.assertTrue(os.path.isabs(self.g.TASKKILL) and self.g.TASKKILL.lower().endswith("taskkill.exe"))
        self.assertTrue(os.path.isabs(self.g.TASKLIST))

    def test_apply_skipped_while_game_runs(self):
        with mock.patch.object(self.g, "_run") as run, mock.patch.object(subprocess, "Popen") as pop:
            self.assertFalse(self.g.apply_profile(3, game_running=True))
            run.assert_not_called()
            pop.assert_not_called()

    def test_users_afterburner_is_not_killed(self):
        with mock.patch.object(self.g, "_ab_running", lambda: True), \
                mock.patch.object(self.g, "_kill_ab") as kill, \
                mock.patch.object(self.g.time, "sleep"), mock.patch.object(subprocess, "Popen") as pop:
            self.assertTrue(self.g.apply_profile(3))
            kill.assert_not_called()
            pop.assert_called_once()

    def test_our_own_afterburner_is_closed(self):
        with mock.patch.object(self.g, "_ab_running", lambda: False), \
                mock.patch.object(self.g, "_kill_ab") as kill, \
                mock.patch.object(self.g.time, "sleep"), mock.patch.object(subprocess, "Popen"):
            self.assertTrue(self.g.apply_profile(3))
            self.assertEqual(kill.call_count, 2)       # leftover cleanup, then closing what we started

    def test_stop_without_benchmark_is_harmless(self):
        self.g.stop()

    def test_stop_terminates_running_benchmark(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.kill)
        self.g._bench_proc = p
        try:
            self.g.stop()
            self.assertIsNotNone(p.poll())
        finally:
            self.g._bench_proc = None


class CurveToolWrites(unittest.TestCase):
    def test_backup_once_and_atomic_write(self):
        from argus import curve_tool as ct
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "VEN_10DE.cfg")
            with open(cfg, "w") as f:
                f.write("orig")
            with mock.patch.object(ct, "BACKUP_DIR", os.path.join(d, "bk")), \
                    mock.patch.object(ct, "_backed_up", set()):
                ct.backup_once(cfg)
                ct.backup_once(cfg)
                ct.write_atomic(cfg, "a\nb\n")
                baks = os.listdir(os.path.join(d, "bk"))
                self.assertEqual(len(baks), 1)
                with open(os.path.join(d, "bk", baks[0])) as f:
                    self.assertEqual(f.read(), "orig")
            with open(cfg, "rb") as f:
                self.assertEqual(f.read(), b"a\r\nb\r\n")
            self.assertEqual(sorted(os.listdir(d)), ["VEN_10DE.cfg", "bk"])


if __name__ == "__main__":
    unittest.main()
