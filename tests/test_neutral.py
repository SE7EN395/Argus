"""A fresh install carries nobody's setup, and game folders the user picks are searched safely."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import game_profiles as GP                      # noqa: E402
from argus import cpu_info                                 # noqa: E402
from argus import games                                    # noqa: E402
from argus import sessions                                 # noqa: E402
from argus import settings_check as SC                     # noqa: E402
from argus.governor import CpuCapGovernor             # noqa: E402
from argus import profile_advisor as PA                    # noqa: E402


def touch(path, size=1):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)


class NeutralDefaults(unittest.TestCase):
    def test_new_profile_is_a_safe_preset(self):
        p = GP.new_profile("Some Game", "game.exe")
        self.assertEqual((p["ab"], p["ab_profile"], p["cpu_cap_mhz"]), (False, 1, 0))
        self.assertTrue(p["governor"])

    def test_new_profile_follows_the_users_gpu_curve_choice(self):
        p = GP.new_profile("Some Game", "game.exe", True, 4)
        self.assertEqual((p["ab"], p["ab_profile"]), (True, 4))

    def test_no_game_folder_is_assumed(self):
        self.assertNotIn(os.path.normcase(r"C:\Games"), [os.path.normcase(r) for r in games.DEFAULT_ROOTS])

    def test_gpu_curve_is_only_suggested_to_people_who_use_one(self):
        sms = [{"duration_s": 600, "gpu": {"avg": 85, "max": 89}, "cpu": {"avg": 60, "max": 70},
                "pct": {"gpu_hot": 20}}] * 3
        fields = lambda **kw: [s["field"] for s in PA.suggest(GP.new_profile("g", "g.exe"), sms, **kw)[0]]
        self.assertNotIn("ab", fields())
        self.assertIn("ab", fields(gpu_slot=3))


class GameFolders(unittest.TestCase):
    def test_finds_the_main_program_of_each_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            touch(os.path.join(tmp, "Racer", "bin", "racer.exe"), 50)
            touch(os.path.join(tmp, "Racer", "tool.exe"), 5)
            touch(os.path.join(tmp, "Racer", "_Redist", "huge.exe"), 500)
            touch(os.path.join(tmp, "Racer", "setup.exe"), 900)
            touch(os.path.join(tmp, "Empty", "readme.txt"))
            touch(os.path.join(tmp, "solo.exe"))
            found = games.find_games(tmp)
        self.assertEqual([(n, os.path.basename(e)) for n, e in found], [("Racer", "racer.exe"), ("solo", "solo.exe")])

    def test_missing_folder_finds_nothing(self):
        self.assertEqual(games.find_games(os.path.join(tempfile.gettempdir(), "no-such-argus-folder")), [])

    def test_broad_folders_are_refused(self):
        for path in ("C:\\", os.environ.get("SystemRoot", r"C:\Windows"), os.path.expanduser("~"),
                     os.environ.get("ProgramFiles", r"C:\Program Files")):
            self.assertIsNotNone(games.folder_problem(path), path)
        self.assertIsNone(games.folder_problem(r"D:\My Games"))

    def test_folders_holding_personal_or_program_data_are_refused(self):
        home = os.path.expanduser("~")
        for path in (os.path.join(home, "AppData"), os.path.dirname(home), os.path.join(home, "Downloads"),
                     os.path.join(home, "Desktop"), os.path.join(home, "Documents")):
            self.assertIsNotNone(games.folder_problem(path), path)
        self.assertIsNone(games.folder_problem(os.path.join(home, "Documents", "Games")))


class ThisCpu(unittest.TestCase):
    def feed(self, g, temp, seconds, start=0):
        out = []
        for t in range(start, start + seconds):
            new = g.update(temp, float(t))
            if new is not None:
                out.append(new)
        return out

    def test_the_first_cap_is_below_what_this_cpu_reached(self):
        for peak, first in ((4000, 3600), (5000, 4500)):
            g = CpuCapGovernor(87, 2000, 0)
            g.note_clock(peak, 2500)
            self.assertEqual(self.feed(g, 92, 20)[0], first)
            self.feed(g, 60, 2 * CpuCapGovernor.RECOVER_S, start=20)
            self.assertEqual(g.cap, 0)                       # and it soon lets go once cool

    def test_the_base_clock_is_used_before_a_clock_is_seen(self):
        g = CpuCapGovernor(87, 2000, 0)
        g.note_clock(None, 3800)
        self.assertEqual(self.feed(g, 92, 20)[0], 3400)

    def test_base_clock_is_read_or_zero(self):
        mhz = cpu_info.base_mhz()
        self.assertTrue(mhz == 0 or (800 <= mhz <= 7000 and mhz % 100 == 0), mhz)

    def test_only_unrestricted_clocks_are_kept_apart(self):
        saved = sessions.MIN_SESSION_S
        sessions.MIN_SESSION_S = 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                r = sessions.SessionRecorder(tmp)
                r.start("g.exe")
                r.add(cpu_mhz=4800, cpu_free=True)
                r.add(cpu_mhz=5000)
                sm = sessions.load(r.finish())["summary"]
        finally:
            sessions.MIN_SESSION_S = saved
        self.assertEqual((sm["cpu_mhz"]["max"], sm["cpu_mhz_free"]["max"]), (5000, 4800))


class Upgrade(unittest.TestCase):
    def test_an_older_settings_file_keeps_its_curve_base_and_is_told_about_folders(self):
        s = SC.upgrade({"mode": "auto"}, {"afterburner_base": "Startup", "folders_notice": False})
        self.assertEqual((s["afterburner_base"], s["folders_notice"]), ("Profile4", True))

    def test_new_and_current_installs_are_left_alone(self):
        for disk in (None, {"afterburner_base": "Startup"}):
            s = SC.upgrade(disk, {"afterburner_base": "Startup", "folders_notice": False})
            self.assertEqual((s["afterburner_base"], s["folders_notice"]), ("Startup", False))


class CpuLimits(unittest.TestCase):
    def test_default_floor_and_first_guard_cap_follow_the_base_clock(self):
        from argus import cpu_info
        for base, floor, first in ((3800, 2600, 3600), (2400, 1600, 2200), (5000, 3000, 4700), (0, 2600, 3600)):
            self.assertEqual((cpu_info.default_floor_mhz(base), cpu_info.below_base_mhz(base)), (floor, first), base)

    def test_the_heat_guard_starts_under_this_cpus_base_clock(self):
        from argus.governor import HeatGuard
        g = HeatGuard(92, 1600, 0, base_mhz=2400)
        g.update(95, 0)
        self.assertEqual(g.update(95, 30), 2200)


if __name__ == "__main__":
    unittest.main()
