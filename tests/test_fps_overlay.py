"""FPS meter (PresentMon output parsing and lifecycle), the in-game overlay picture, and when a session
report deserves to pop up. Run: python -m unittest discover -s tests
"""
import io
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs

from argus import fps as F                                 # noqa: E402
from argus import overlay                                  # noqa: E402
from argus import sessions                                 # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402

HEADER = ("Application,ProcessID,SwapChainAddress,PresentRuntime,SyncInterval,PresentFlags,AllowsTearing,"
          "PresentMode,CPUStartTime,FrameTime,CPUBusy\n")


def rows(app, frame_ms, n):
    return "".join(f"{app},1,0x1,DXGI,0,0,0,Flip,{i * frame_ms:.3f},{frame_ms:.4f},1.0\n" for i in range(n))


class FakePresentMon:
    """Looks like the PresentMon process: a stdout to read, and it can be stopped."""
    def __init__(self, text):
        self.stdout = io.StringIO(text)
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


class Meter(unittest.TestCase):
    def make(self, text):
        self.spawned = []

        def spawn(exe, names):
            p = FakePresentMon(text)
            self.spawned.append((names, p))
            return p
        return F.FpsMeter(exe="presentmon.exe", spawn=spawn)

    def settle(self, m, expect_none=False):
        end = time.time() + 2
        while time.time() < end:
            v = m.value()
            if (v is None) == expect_none and (expect_none or v):
                return v
            time.sleep(0.02)
        return m.value()

    def test_fps_from_frame_times(self):
        self.assertAlmostEqual(F.fps_from([1000 / 60] * 200), 60, delta=0.5)
        self.assertAlmostEqual(F.fps_from([1000 / 144] * 500), 144, delta=0.5)
        self.assertIsNone(F.fps_from([]))
        self.assertIsNone(F.fps_from([16.7]))                  # one frame is not a rate
        # only the most recent second counts: a slow start followed by a fast second reads fast
        self.assertAlmostEqual(F.fps_from([100] * 20 + [10] * 100), 100, delta=1)

    def test_reads_presentmon_output(self):
        m = self.make(HEADER + rows("game.exe", 1000 / 60, 300))
        m.follow({"Game.exe"})
        self.assertAlmostEqual(self.settle(m), 60, delta=0.5)
        self.assertEqual(self.spawned[0][0], ("game.exe",))   # names lower-cased

    def test_picks_the_process_that_is_drawing(self):
        m = self.make(HEADER + rows("launcher.exe", 1000 / 30, 20) + rows("game.exe", 1000 / 90, 400))
        m.follow({"launcher.exe", "game.exe"})
        self.assertAlmostEqual(self.settle(m), 90, delta=1)

    def test_goes_quiet_when_frames_stop(self):
        m = self.make(HEADER + rows("game.exe", 1000 / 60, 300))
        m.follow({"game.exe"})
        self.settle(m)
        saved = F.STALE_S
        F.STALE_S = 0.2
        try:
            time.sleep(0.3)
            self.assertIsNone(m.value())                      # paused / loading: no stale number
        finally:
            F.STALE_S = saved

    def test_restarts_only_when_the_game_changes_and_stops_cleanly(self):
        m = self.make(HEADER + rows("game.exe", 16, 10))
        m.follow({"game.exe"})
        m.follow({"GAME.EXE"})                                # same set: no restart
        self.assertEqual(len(self.spawned), 1)
        m.follow({"game.exe", "game-real.exe"})               # the real game appeared after its launcher
        self.assertEqual(len(self.spawned), 2)
        self.assertTrue(self.spawned[0][1].terminated)
        m.follow(set())                                       # game over
        self.assertTrue(self.spawned[1][1].terminated)
        self.assertIsNone(m.value())

    def test_unexpected_output_is_ignored_not_crashed(self):
        m = self.make("something else entirely\n1,2,3\n")
        with self.assertLogs("argus", level="WARNING"):
            m.follow({"game.exe"})
            time.sleep(0.2)
        self.assertIsNone(m.value())

    def test_without_presentmon_nothing_starts(self):
        m = F.FpsMeter(exe="", spawn=lambda *a: self.fail("must not start"))
        self.assertFalse(m.available)
        m.follow({"game.exe"})
        self.assertIsNone(m.value())

    def test_dry_run_never_starts_the_real_program(self):
        self.assertIsNone(F.FpsMeter._default_spawn("presentmon.exe", ("game.exe",)))


class FollowsTheGame(LoopHarness, unittest.TestCase):
    def test_controller_measures_only_while_a_game_runs(self):
        c = self.start(game_profiles={})
        calls = []
        c.fps.follow = lambda names: calls.append(set(names))
        c.fps.value = lambda: 75.0 if calls and calls[-1] else None
        c.games.last_names = {"beta.exe"}
        self.found = "beta.exe"
        self.wait(lambda: c.snapshot().get("fps") == 75.0, "FPS not published during the game")
        self.assertIn({"beta.exe"}, calls)
        self.found = None
        c.games.last_names = set()
        self.wait(lambda: calls and calls[-1] == set(), "FPS meter not stopped after the game", timeout=8)
        self.stop()


class OverlayPicture(unittest.TestCase):
    def test_draws_with_all_readings_and_with_none(self):
        full = overlay.render(fps=143, cpu=71, gpu=64, cpu_mhz=3620, gpu_mhz=2235)
        empty = overlay.render()
        for img in (full, empty):
            self.assertEqual(img.mode, "RGBA")
            self.assertTrue(150 < img.width < 450 and 50 < img.height < 150, img.size)
        self.assertEqual(full.size, empty.size)              # no jumping around as values come and go

    def test_size_stays_put_as_numbers_change(self):
        a = overlay.render(fps=9, cpu=45, gpu=40, cpu_mhz=900, gpu_mhz=300)
        b = overlay.render(fps=240, cpu=99, gpu=95, cpu_mhz=5100, gpu_mhz=2900)
        self.assertEqual(a.size, b.size)

    def test_colours_follow_the_readings(self):
        self.assertEqual(overlay._fps_rgb(120), overlay.FPS_GOOD)
        self.assertEqual(overlay._fps_rgb(45), overlay.FPS_OK)
        self.assertEqual(overlay._fps_rgb(20), overlay.FPS_LOW)
        self.assertEqual(overlay._temp_rgb(70), overlay.TEXT_RGB)
        self.assertEqual(overlay._temp_rgb(85), overlay.WARM_RGB)
        self.assertEqual(overlay._temp_rgb(92), overlay.HOT_RGB)

    def test_corners_are_transparent_and_the_card_is_see_through(self):
        img = overlay.render(fps=60, cpu=60, gpu=60, cpu_mhz=3000, gpu_mhz=2000)
        self.assertEqual(img.getpixel((0, 0))[3], 0)                       # rounded corner
        mid_plate = img.getpixel((img.width - 6, img.height // 2))[3]
        self.assertTrue(60 < mid_plate < 230, mid_plate)                     # glass, not solid


class SessionAttention(unittest.TestCase):
    def sm(self, **kw):
        base = {"pct": {"cpu_limit": 0, "gpu_hot": 0, "gpu_throttle": 0, "battery": 0}, "dropouts": 0, "alerts": 0}
        base["pct"].update(kw.pop("pct", {}))
        base.update(kw)
        return base

    def test_a_clean_session_needs_nothing(self):
        self.assertEqual(sessions.needs_attention(self.sm()), [])
        self.assertEqual(sessions.needs_attention(self.sm(pct={"battery": 100})), [])   # battery alone is fine

    def test_each_problem_is_reported(self):
        self.assertEqual(len(sessions.needs_attention(self.sm(pct={"cpu_limit": 12}))), 1)
        self.assertEqual(len(sessions.needs_attention(self.sm(pct={"gpu_hot": 10}))), 1)
        self.assertEqual(len(sessions.needs_attention(self.sm(pct={"gpu_throttle": 5}))), 1)
        self.assertEqual(len(sessions.needs_attention(self.sm(dropouts=1))), 1)
        self.assertEqual(len(sessions.needs_attention(self.sm(alerts=2))), 1)
        self.assertEqual(sessions.needs_attention(self.sm(pct={"cpu_limit": 9, "gpu_hot": 9, "gpu_throttle": 4})), [])

    def test_old_sessions_without_some_fields_are_fine(self):
        self.assertEqual(sessions.needs_attention({"pct": {}}), [])
        self.assertEqual(sessions.needs_attention({}), [])

class SessionFps(unittest.TestCase):
    def test_fps_is_summarised_with_a_low(self):
        saved = (sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S)
        sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S = 0, 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                r = sessions.SessionRecorder(tmp)
                r.start("g.exe")
                for v in [60] * 95 + [20] * 5:
                    r.add(cpu=60, fps=v)
                d = sessions.load(r.finish())
        finally:
            sessions.MIN_SESSION_S, sessions.TIMELINE_EVERY_S = saved
        self.assertEqual(d["summary"]["fps"]["avg"], 58.0)
        self.assertEqual(d["summary"]["fps_low"], 60)          # 5th percentile of 100 readings: index 5
        self.assertEqual(d["timeline_cols"][-1], "fps")
        self.assertTrue(sessions.clock_summary(d["summary"]).startswith("FPS avg 58 (low 60)"))


if __name__ == "__main__":
    unittest.main()
