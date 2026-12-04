"""Made-up game profiles for the tests."""
import copy

SAMPLE = {
    "alpha.exe": {"name": "Alpha Game", "fan": "target", "target_c": 75, "perf": True, "cpu_cap_mhz": 0,
                  "ab": False, "ab_profile": 3, "governor": True, "limit_c": 87, "floor_mhz": 2800, "cpu_max_pct": 100},
    "beta.exe": {"name": "Beta Game", "fan": "target", "target_c": 74, "perf": True, "cpu_cap_mhz": 4200,
                 "ab": True, "ab_profile": 3, "governor": True, "limit_c": 85, "floor_mhz": 3000, "cpu_max_pct": 100},
}


def sample():
    return copy.deepcopy(SAMPLE)
