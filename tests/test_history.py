"""History: grouping sessions per game, trends, comparing two sessions, CSV export, the trend picture,
and game detection ignoring tools that live inside game folders. Run: python -m unittest discover -s tests
"""
import csv
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import games                                    # noqa: E402
from argus import history_views as hv                      # noqa: E402
from argus import sessions                                 # noqa: E402
from argus import ui_widgets as ui                         # noqa: E402


def sm(game, start, profile=None, cpu=(60, 80), gpu=(55, 70), fps=None, **kw):
    out = {"game": game, "start": start, "duration_s": 600, "cpu": {"avg": cpu[0], "max": cpu[1]},
           "gpu": {"avg": gpu[0], "max": gpu[1]}, "pct": {"cpu_limit": 0, "gpu_hot": 0}, "dropouts": 0,
           "alerts": 0, "info": {"profile": profile} if profile else {}}
    if fps:
        out["fps"] = {"avg": fps, "max": fps + 20}
    out.update(kw)
    return out


class Grouping(unittest.TestCase):
    def test_profile_and_exe_named_sessions_of_one_game_are_grouped(self):
        items = [("c", sm("Alpha Game", "2026-11-22T10:00:00", profile="alpha.exe")),
                 ("a", sm("alpha.exe", "2026-11-01T10:00:00")),
                 ("b", sm("Beta Game", "2026-11-20T17:51:36", profile="beta.exe"))]
        g = sessions.by_game(items)
        self.assertEqual(set(g), {"Alpha Game", "Beta Game"})        # newest name labels the group
        self.assertEqual([x["_path"] for x in g["Alpha Game"]], ["a", "c"])  # oldest first

    def test_trend_text(self):
        one = [sm("g", "2026-11-19T07:00:00")]
        self.assertIn("one session", sessions.trend_text(one))
        two = [sm("g", "2026-11-19T07:00:00", cpu=(60, 91), fps=80), sm("g", "2026-11-20T07:00:00", cpu=(60, 85), fps=92)]
        t = sessions.trend_text(two)
        self.assertIn("CPU peak 91 → 85 °C", t)
        self.assertIn("FPS 80 → 92", t)


class Compare(unittest.TestCase):
    def rows(self, a, b):
        return {label: (ta, tb, v) for label, ta, tb, v in sessions.compare(a, b)}

    def test_verdicts(self):
        old = sm("g", "1", cpu=(70, 95), gpu=(60, 80), fps=60, dropouts=2)
        new = sm("g", "2", cpu=(65, 88), gpu=(62, 85), fps=75, dropouts=0)
        r = self.rows(old, new)
        self.assertEqual(r["CPU peak"], ("95 °C", "88 °C", "better"))   # cooler is better
        self.assertEqual(r["GPU peak"], ("80 °C", "85 °C", "worse"))
        self.assertEqual(r["FPS average"], ("60", "75", "better"))      # more FPS is better
        self.assertEqual(r["Fan dropouts"][2], "better")
        self.assertIsNone(r["Duration"][2])                             # no "better" for neutral facts

    def test_rows_with_no_data_on_either_side_are_left_out(self):
        r = self.rows(sm("g", "1"), sm("g", "2"))
        self.assertNotIn("FPS average", r)                              # neither recorded FPS
        self.assertIn("CPU peak", r)

    def test_one_sided_values_show_a_dash(self):
        r = self.rows(sm("g", "1"), sm("g", "2", fps=70))
        self.assertEqual(r["FPS average"], ("—", "70", None))


class Export(unittest.TestCase):
    def test_old_and_new_sessions_export_by_column_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, cols, row in (
                    ("old", ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w"], [0.9, 40.8, None, 1800, 1800, 12.5, None]),
                    ("new", ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w", "cpu_mhz", "gpu_mhz", "fps"],
                     [1.0, 70, 60, 3000, 3000, 20.0, 40.0, 3600, 1800, 88])):
                p = os.path.join(tmp, f"{name}.json")
                with open(p, "w", encoding="utf-8") as f:
                    json.dump({"summary": {}, "timeline_cols": cols, "timeline": [row]}, f)
                out = sessions.export_csv(p, os.path.join(tmp, "exports"))
                with open(out, encoding="utf-8") as f:
                    got = list(csv.reader(f))
                self.assertEqual(got[0], cols)
                self.assertEqual(len(got[1]), len(cols))
                self.assertEqual(got[1][2], "" if name == "old" else "60")   # missing values are blank


class TrendPicture(unittest.TestCase):
    def test_draws_for_one_many_and_partial_sessions(self):
        from PIL import Image
        for sms in ([sm("g", "2026-11-19T07:00:00")],
                    [sm("g", f"2026-11-{d:02d}T07:00:00", fps=60 + d) for d in range(1, 12)],
                    [sm("g", "2026-11-19T07:00:00", cpu=(None, None)), sm("g", "2026-11-20T07:00:00")]):
            img = Image.new("RGBA", (1200, 300), ui.hex_rgb(ui.SURFACE))
            hv.paint(img, 1200, 300, 2, sms)
            self.assertGreater(len(set(img.getdata())), 5)            # something was drawn


class DetectionSkipsTools(unittest.TestCase):
    def detector(self, root):
        d = games.GameDetector()
        d._roots = [os.path.normcase(os.path.normpath(root)) + os.sep]
        d._roots_t = 1e18                                        # don't rescan the real disk
        return d

    def test_tools_in_helper_folders_are_not_games(self):
        d = self.detector(r"D:\Library")
        self.assertEqual(d._game_for_path(r"D:\Library\Some Game\Binaries\Win64\Game.exe"), "some game")
        self.assertIsNone(d._game_for_path(r"D:\Library\Some Game\_Redist\Tool.exe"))
        self.assertIsNone(d._game_for_path(r"D:\Library\Some Game\_CommonRedist\DirectX\dxsetup.exe"))
        self.assertIsNone(d._game_for_path(r"D:\Library\Some Game\Installers\vc_redist.x64.exe"))
        # a game whose own folder is called "Support..." at the top level is still a game
        self.assertEqual(d._game_for_path(r"D:\Library\Support Hero\Hero.exe"), "support hero")

    def test_tool_names_are_excluded(self):
        for name in ("Example-Launcher.exe", "setup.exe", "unins000.exe", "crs-handler.exe"):
            self.assertTrue(games.EXCLUDE_NAME.search(name), name)
        for name in ("beta.exe", "alpha.exe", "gamma.exe", "Cyberpunk2077.exe",
                     "acrs-handler.exe", "crs.exe"):
            self.assertFalse(games.EXCLUDE_NAME.search(name), name)


if __name__ == "__main__":
    unittest.main()
