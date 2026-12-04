"""Clocks in saved sessions, old sessions still readable, Max state shown while a game runs.
Run: python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import controller as C                          # noqa: E402
from argus import game_profiles as GP                      # noqa: E402
from sample_profiles import sample    # noqa: E402
from argus import sessions                                 # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402


class SessionClocks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S)
        sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S = 0, 0

    def tearDown(self):
        sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S = self.saved
        self.tmp.cleanup()

    def record(self, rows):
        r = sessions.SessionRecorder(self.tmp.name)
        r.start("test.exe")
        for kw in rows:
            r.add(**kw)
        return sessions.load(r.finish())

    def test_clocks_are_summarised_and_kept_in_the_timeline(self):
        d = self.record([dict(cpu=70, gpu=65, cpu_w=20, gpu_w=40, fan1=3000, fan2=3000, cpu_mhz=3600, gpu_mhz=1500),
                         dict(cpu=72, gpu=66, cpu_w=22, gpu_w=60, fan1=3100, fan2=3100, cpu_mhz=3800, gpu_mhz=1800)])
        sm = d["summary"]
        self.assertEqual(sm["cpu_mhz"], {"avg": 3700.0, "max": 3800.0})
        self.assertEqual(sm["gpu_mhz"], {"avg": 1650.0, "max": 1800.0})
        self.assertEqual(d["timeline_cols"][7:9], ["cpu_mhz", "gpu_mhz"])
        self.assertEqual(d["timeline"][0][7:9], [3600, 1500])
        # the original columns keep their positions, so existing readers of the file are unaffected
        self.assertEqual(d["timeline_cols"][:7], ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w"])
        self.assertEqual(d["timeline"][0][1], 70)

    def test_a_session_without_clock_readings_still_saves(self):
        d = self.record([dict(cpu=70, gpu=None, cpu_w=20)])
        self.assertEqual(d["summary"]["cpu_mhz"], {"avg": None, "max": None})
        self.assertEqual(sessions.clock_summary(d["summary"]), "")

    def test_clock_summary_text(self):
        d = self.record([dict(cpu=70, gpu=65, gpu_w=40, cpu_mhz=3600, gpu_mhz=1500),
                         dict(cpu=72, gpu=66, gpu_w=60, cpu_mhz=3800, gpu_mhz=1800)])
        text = sessions.clock_summary(d["summary"])
        self.assertIn("CPU clock avg 3.7 GHz (max 3.8)", text)
        self.assertIn("GPU clock avg 1650 MHz (max 1800)", text)
        self.assertIn("GPU power avg 50 W (max 60)", text)

    def test_sessions_saved_by_the_previous_version_still_load_and_list(self):
        old = {"summary": {"game": "alpha.exe", "start": "2026-11-01T10:00:00", "duration_s": 2327,
                           "cpu": {"avg": 53.8, "max": 91.4}, "gpu": {"avg": 50.0, "max": 52.0},
                           "cpu_w": {"avg": 14.9, "max": 56.3}, "gpu_w": {"avg": 17.7, "max": 18.9},
                           "fan1": {"avg": 2759.0, "max": 5500}, "fan2": {"avg": 2760.0, "max": 5500},
                           "pct": {}, "alerts": 1, "dropouts": 2, "info": {}},
               "events": [], "timeline_cols": ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w"],
               "timeline": [[0.9, 40.8, 34.0, 1800, 1800, 12.5, None]]}
        path = os.path.join(self.tmp.name, "20261101-100000_alpha.exe.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(old, f)
        self.assertEqual(sessions.load(path)["summary"]["game"], "alpha.exe")
        self.assertEqual([s["game"] for _, s in sessions.list_sessions(self.tmp.name)], ["alpha.exe"])
        text = sessions.clock_summary(old["summary"])                     # no clocks were recorded: none invented
        self.assertNotIn("clock", text)
        self.assertEqual(text, "GPU power avg 18 W (max 19)")             # the power it did record still shows


class MaxStateStatus(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        C.Controller.dry_pct_calls.clear()
        C.Controller.dry_pct_value = 99

    def test_status_shows_the_max_state_only_while_a_game_holds_it(self):
        c = self.start(game_profiles=sample(), game_cpu_max_pct=100)
        self.assertIsNone(c.snapshot().get("max_state"))
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("max_state") == 100, "Max state not reported during the game")
        self.found = None
        self.wait(lambda: c.snapshot().get("max_state") is None, "Max state still reported after the game", timeout=40)
        self.stop()

    def test_status_is_empty_when_the_feature_is_off_for_the_game(self):
        profs = sample()
        profs["beta.exe"]["cpu_max_pct"] = 0
        c = self.start(game_profiles=profs, game_cpu_max_pct=100)
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "no boost")
        self.assertIsNone(c.snapshot().get("max_state"))
        self.stop()

    def test_status_reports_it_even_when_the_value_was_already_100(self):
        C.Controller.dry_pct_value = 100               # user's own value already matches: nothing to write or restore
        c = self.start(game_profiles={}, game_cpu_max_pct=100)
        self.found = "somegame.exe"
        self.wait(lambda: c.snapshot().get("max_state") == 100, "not reported")
        self.assertEqual(C.Controller.dry_pct_calls, [])
        self.stop()


if __name__ == "__main__":
    unittest.main()
