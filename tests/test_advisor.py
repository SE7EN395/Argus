"""Profile suggestions from recorded sessions. Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import game_profiles as GP                      # noqa: E402
from argus import profile_advisor as PA                    # noqa: E402


def sm(start="2026-11-20T10:00:00", minutes=20, cpu=(70, 85), gpu=(65, 78), cpu_w=30, fan=3500,
       cpu_limit=0, gpu_hot=0, gpu_thr=0, dropouts=0, game="g.exe", profile=None, mhz=5000):
    return {"game": game, "start": start, "duration_s": minutes * 60,
            "cpu": {"avg": cpu[0], "max": cpu[1]}, "gpu": {"avg": gpu[0], "max": gpu[1]},
            "cpu_w": {"avg": cpu_w, "max": cpu_w + 20}, "fan1": {"avg": fan, "max": 5500},
            "cpu_mhz_free": {"avg": mhz and mhz - 800, "max": mhz},
            "pct": {"cpu_limit": cpu_limit, "gpu_hot": gpu_hot, "gpu_throttle": gpu_thr},
            "dropouts": dropouts, "alerts": 0, "info": {"profile": profile} if profile else {}}


def three(**kw):
    return [sm(start=f"2026-11-2{i}T10:00:00", **kw) for i in range(3)]


def profile(**kw):
    p = GP.clean({"name": "Test", "fan": "target", "target_c": 75, "cpu_cap_mhz": 0, "ab": False,
                  "governor": True, "cpu_max_pct": 100})
    p.update(kw)
    return p


def fields(result):
    return {s["field"]: s["value"] for s in result[0]}


class Advisor(unittest.TestCase):
    def test_needs_three_real_sessions(self):
        sug, notes, used = PA.suggest(profile(), [sm(), sm(minutes=2), sm(minutes=1)])
        self.assertEqual(sug, [])
        self.assertEqual(used, 1)
        self.assertIn("Not enough", notes[0])

    def test_cpu_at_its_limit_gets_a_cap_and_no_turbo(self):
        r = PA.suggest(profile(), three(cpu=(85, 99), cpu_limit=12))
        f = fields(r)
        self.assertEqual(f["cpu_cap_mhz"], 4200)
        self.assertEqual(f["cpu_max_pct"], 0)
        self.assertTrue(all(s["reason"] for s in r[0]))

    def test_the_cap_follows_what_this_cpu_reached(self):
        for mhz, hot, light in ((5000, 4200, 3800), (4000, 3400, 3000)):
            self.assertEqual(fields(PA.suggest(profile(), three(cpu=(85, 99), cpu_limit=12, mhz=mhz)))["cpu_cap_mhz"], hot)
            self.assertEqual(fields(PA.suggest(profile(), three(cpu=(55, 70), gpu=(70, 80), cpu_w=18, mhz=mhz)))
                             ["cpu_cap_mhz"], light)

    def test_without_a_recorded_clock_no_cap_is_guessed_and_it_says_why(self):
        sug, notes, _ = PA.suggest(profile(cpu_max_pct=0), three(cpu=(85, 99), cpu_limit=30, mhz=None))
        self.assertNotIn("cpu_cap_mhz", fields((sug,)))
        self.assertTrue(any("No CPU cap is suggested" in n for n in notes), notes)
        self.assertFalse(any("well tuned" in n for n in notes), notes)

    def test_a_capped_clock_is_not_taken_for_the_cpus_own(self):
        sms = three(cpu=(85, 99), cpu_limit=12, mhz=None)
        for s in sms:
            s["cpu_mhz"] = {"avg": 4100, "max": 4200}            # recorded under a cap
        self.assertNotIn("cpu_cap_mhz", fields(PA.suggest(profile(), sms)))

    def test_a_hot_cpu_at_the_lowest_cap_is_not_called_well_tuned(self):
        sug, notes, _ = PA.suggest(profile(cpu_cap_mhz=2800, floor_mhz=2600, cpu_max_pct=0),
                                   three(cpu=(85, 99), cpu_limit=12))
        self.assertEqual(sug, [])
        self.assertFalse(any("well tuned" in n for n in notes), notes)

    def test_the_gpu_curve_suggestion_never_means_stock(self):
        hot = three(gpu=(80, 89), gpu_hot=15)
        for slot in (0, 1):
            self.assertNotIn("ab", fields(PA.suggest(profile(ab_profile=1), hot, gpu_slot=slot)))
        for p in (profile(ab_profile=1), profile(ab=True, ab_profile=1)):
            s = next(x for x in PA.suggest(p, hot, gpu_slot=5)[0] if x["field"] == "ab")
            self.assertEqual(s["also"], {"ab_profile": 5})

    def test_an_existing_cap_is_stepped_down_but_never_below_the_floor(self):
        self.assertEqual(fields(PA.suggest(profile(cpu_cap_mhz=4200), three(cpu=(85, 99), cpu_limit=12)))
                         ["cpu_cap_mhz"], 3900)
        self.assertNotIn("cpu_cap_mhz", fields(PA.suggest(profile(cpu_cap_mhz=2800, floor_mhz=2600),
                                                          three(cpu=(85, 99), cpu_limit=12))))

    def test_auto_protect_is_suggested_when_off_and_hot(self):
        self.assertTrue(fields(PA.suggest(profile(governor=False), three(cpu=(85, 99), cpu_limit=12)))["governor"])

    def test_light_cpu_with_a_hotter_gpu_gets_a_modest_cap(self):
        f = fields(PA.suggest(profile(), three(cpu=(55, 70), gpu=(70, 80), cpu_w=18)))
        self.assertEqual(f["cpu_cap_mhz"], 3800)

    def test_hot_gpu_gets_the_curve_and_max_fans(self):
        f = fields(PA.suggest(profile(), three(gpu=(80, 89), gpu_hot=15), gpu_slot=5))
        self.assertTrue(f["ab"])
        self.assertEqual(f["fan"], "max")

    def test_max_fans_on_a_cool_game_suggests_holding_75(self):
        f = fields(PA.suggest(profile(fan="max"), three(cpu=(55, 68), gpu=(58, 70), cpu_w=30)))
        self.assertEqual(f["fan"], "target")

    def test_fans_flat_out_to_hold_the_target_suggest_two_degrees_warmer(self):
        f = fields(PA.suggest(profile(target_c=74), three(cpu=(70, 82), gpu=(68, 80), fan=5300)))
        self.assertEqual(f["target_c"], 76)

    def test_a_well_tuned_profile_gets_a_reassuring_note(self):
        sug, notes, _ = PA.suggest(profile(), three(cpu=(65, 85), gpu=(66, 80), cpu_w=35))
        self.assertEqual(sug, [])
        self.assertIn("well tuned", notes[0])

    def test_dropouts_are_mentioned_but_not_turned_into_a_setting(self):
        sug, notes, _ = PA.suggest(profile(), three(dropouts=1))
        self.assertTrue(any("dropped out 3" in n for n in notes))

    def test_only_the_latest_sessions_count(self):
        old_hot = [sm(start=f"2026-10-0{i}T10:00:00", cpu=(90, 99), cpu_limit=30) for i in range(1, 4)]
        recent_cool = [sm(start=f"2026-11-2{i}T10:00:00", cpu=(60, 80)) for i in range(5)]
        self.assertNotIn("cpu_cap_mhz", fields(PA.suggest(profile(), old_hot + recent_cool)))

    def test_no_suggestion_repeats_the_current_value(self):
        f = fields(PA.suggest(profile(cpu_cap_mhz=0, cpu_max_pct=0), three(cpu=(85, 99), cpu_limit=12)))
        self.assertNotIn("cpu_max_pct", f)

    def test_finds_the_games_sessions_under_both_names(self):
        allsm = [sm(game="alpha.exe"), sm(game="Alpha Game", profile="alpha.exe"), sm(game="other.exe")]
        self.assertEqual(len(PA.sessions_for("alpha.exe", "Alpha Game", allsm)), 2)


if __name__ == "__main__":
    unittest.main()
