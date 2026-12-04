"""Per-game profiles: how Argus runs the machine for a specific game.

A profile is keyed by the game's process name (lower case, e.g. "game.exe") and says:
  fan        "max" (full speed), "target" (hold target_c) or "auto" (the fan curve)
  target_c   temperature to hold when fan == "target"
  perf       HP Performance mode (higher CPU/GPU power limits)
  cpu_cap_mhz  top CPU clock while gaming, 0 = no cap
  cpu_max_pct  Windows "Maximum processor state" (AC) while gaming, 0 = leave it alone, else 50-100.
               100 allows turbo boost when your everyday value is lower (e.g. 99 = no boost).
  ab / ab_profile  apply an MSI Afterburner GPU curve (slot 1-5)
  governor   let the thermal governor lower the CPU cap when the hottest part stays above limit_c
  limit_c / floor_mhz  the governor's temperature limit and the lowest cap it may use
Games without a profile use the global Game-tab settings.
"""
from argus import cpu_info

FANS = ("max", "target", "auto")

DEFAULT_PROFILE = {
    "name": "", "fan": "target", "target_c": 75, "perf": True, "cpu_cap_mhz": 0,
    "ab": False, "ab_profile": 1, "governor": True, "limit_c": 87, "floor_mhz": cpu_info.default_floor_mhz(),
    "cpu_max_pct": 100,
}

def _num(v, lo, hi, default, integer=True):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
        return default
    v = max(lo, min(hi, v))
    return int(round(v)) if integer else float(v)


def clean(profile, fallback=None):
    """A complete, validated copy of `profile`; anything invalid falls back to `fallback` (or the default)."""
    base = dict(DEFAULT_PROFILE)
    if fallback:
        base.update(fallback)
    p = profile if isinstance(profile, dict) else {}
    out = dict(base)
    name = p.get("name", base["name"])
    out["name"] = name.strip()[:40] if isinstance(name, str) else base["name"]
    out["fan"] = p.get("fan") if p.get("fan") in FANS else base["fan"]
    out["target_c"] = _num(p.get("target_c"), 55, 90, base["target_c"])
    out["perf"] = p["perf"] if isinstance(p.get("perf"), bool) else base["perf"]
    cap = p.get("cpu_cap_mhz")
    out["cpu_cap_mhz"] = 0 if cap == 0 and not isinstance(cap, bool) else _num(cap, 1500, 6000, base["cpu_cap_mhz"])
    pct = p.get("cpu_max_pct")
    out["cpu_max_pct"] = 0 if pct == 0 and not isinstance(pct, bool) else _num(pct, 50, 100, base["cpu_max_pct"])
    out["ab"] = p["ab"] if isinstance(p.get("ab"), bool) else base["ab"]
    out["ab_profile"] = _num(p.get("ab_profile"), 1, 5, base["ab_profile"])
    out["governor"] = p["governor"] if isinstance(p.get("governor"), bool) else base["governor"]
    out["limit_c"] = _num(p.get("limit_c"), 75, 95, base["limit_c"])
    out["floor_mhz"] = _num(p.get("floor_mhz"), 1500, 5000, base["floor_mhz"])
    if out["cpu_cap_mhz"] and out["floor_mhz"] > out["cpu_cap_mhz"]:
        out["floor_mhz"] = out["cpu_cap_mhz"]               # the floor can't sit above the cap itself
    return out


def clean_all(profiles):
    """Validate a {exe: profile} mapping; keys are lower-cased process names ending in .exe."""
    out = {}
    if isinstance(profiles, dict):
        for key, prof in profiles.items():
            if isinstance(key, str) and key.strip().lower().endswith(".exe"):
                out[key.strip().lower()] = clean(prof)
    return out


def resolve(profiles, names):
    """Pick the profile for whichever running game process matches one. Returns (key, profile) or (None, None)."""
    if not profiles:
        return None, None
    for n in sorted(n.lower() for n in names if n):
        if n in profiles:
            return n, profiles[n]
    return None, None


def new_profile(display_name, exe, ab=False, ab_profile=1):
    """The safe starting preset for a game. `ab`/`ab_profile` carry the user's own Game-tab GPU curve choice."""
    p = dict(DEFAULT_PROFILE)
    p["name"] = display_name or exe
    return clean({**p, "ab": ab, "ab_profile": ab_profile})
