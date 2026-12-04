"""Validation of settings.json: a hand-edited or damaged file must never reach the controller.

Every known key is checked against the type of its default and, where it makes sense, a range
or a list of allowed values. Anything invalid is replaced by the default (and logged).
Unknown keys are left alone.
"""
import copy
import logging

from argus import game_profiles

log = logging.getLogger("argus")

# key: (min, max) for numbers
RANGES = {
    "afterburner_profile": (1, 5),
    "battery_hz": (30, 240),
    "ctrl_tau": (0.5, 30.0),
    "ramp_down": (1, 10),
    "hysteresis": (0.0, 15.0),
    "ppt_lead_c": (0, 10),
    "target_temp_c": (55, 90),
    "temp_limit_c": (75, 95),
    "cap_floor_mhz": (1500, 4500),
    "heat_guard_c": (85, 95),
    "heat_guard_floor_mhz": (1500, 3600),
    "idle_max_pct": (50, 99),          # 100 would let the CPU boost: that is what Cooler idle stops
}
CHOICES = {"mode": ("bios", "auto", "manual", "target"), "game_fan": ("max", "auto"),
           "afterburner_base": ("Startup", "Profile1", "Profile2", "Profile3", "Profile4")}
STR_LISTS = ("game_exes", "game_dirs")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def _clean_curve(v, default, max_rpm):
    if not (isinstance(v, list) and len(v) == len(default)):
        return None
    out = []
    for p, d in zip(v, default):
        if not (isinstance(p, (list, tuple)) and len(p) == 2 and _is_num(p[0]) and _is_num(p[1])):
            return None
        out.append([max(20, min(110, p[0])), int(max(0, min(max_rpm, round(p[1]))))])
    return out


def only_additions(old, new):
    """True if `new` equals `old` except for extra keys (a newer version added fields): a migration,
    not a damaged value."""
    if isinstance(old, dict) and isinstance(new, dict):
        return all(k in new and only_additions(v, new[k]) for k, v in old.items())
    return old == new


MAX_BACKUPS = 5


def _timestamped_backup(path):
    """Copy `path` to <path>.<timestamp>.bak and keep only the newest MAX_BACKUPS of those."""
    import datetime
    import glob
    import os
    import shutil
    stamp = f"{datetime.datetime.now():%Y%m%d-%H%M%S-%f}"
    n = 0
    dst = f"{path}.{stamp}{n:02d}.bak"
    while os.path.exists(dst):               # the clock can tick coarser than the calls: never overwrite one
        n += 1
        dst = f"{path}.{stamp}{n:02d}.bak"   # same length, so the names still sort oldest to newest
    shutil.copy2(path, dst)
    old = sorted(glob.glob(glob.escape(path) + ".2*.bak"))
    for p in old[:-MAX_BACKUPS]:
        try:
            os.remove(p)
        except OSError:
            pass


def upgrade(on_disk, s):
    """Carry a settings file written by an earlier version over to this one (call before persist_migration).
    Such a file has no "afterburner_base": custom curves were then built from Afterburner's Profile4 when it
    existed (still the fallback to Startup when it doesn't), and a games folder was searched without being
    listed, so the user is reminded to add it until they open the folders window."""
    if isinstance(on_disk, dict) and "afterburner_base" not in on_disk:
        s["afterburner_base"] = "Profile4"
        s["folders_notice"] = True
    if isinstance(on_disk, dict) and "welcome_done" not in on_disk:
        s["welcome_done"] = True                # already set up: the first-run window is for new installs
    return s


def persist_migration(path, on_disk, current, save):
    """A newer version added settings (or profile fields): write the upgraded file once, keeping the
    previous one as <path>.bak, so the migration does not repeat on every start.
    `on_disk` is what was read from the file (None if there was no readable file). Returns True if saved."""
    import os
    import shutil
    if not isinstance(on_disk, dict) or on_disk == current:
        return False
    try:
        bak = path + ".bak"
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
        if not only_additions(on_disk, current):
            _timestamped_backup(path)        # user-provided values are being changed or dropped
        added = sorted(set(current) - set(on_disk))
        save(current)
        log.info("settings upgraded and saved (new: %s)", ", ".join(added) or "profile fields")
        return True
    except OSError:
        log.exception("saving upgraded settings failed")
        return False


def sanitize(s, defaults, max_rpm, corners):
    """Returns (clean settings dict, list of keys that were reset/adjusted). Only genuinely invalid values
    are logged as warnings; fields that a newer version simply added are not."""
    s = dict(s)
    bad, damaged = [], []
    for key, default in defaults.items():
        v = s.get(key, default)
        ok = True
        if key in ("curve", "curve_gpu"):
            c = _clean_curve(v, default, max_rpm)
            ok = c is not None
            v = c if ok else None
        elif key == "manual":
            ok = isinstance(v, list) and len(v) == 2 and all(_is_num(x) for x in v)
            v = [int(max(0, min(max_rpm, round(x)))) for x in v] if ok else None
        elif key in CHOICES:
            ok = v in CHOICES[key]
        elif key == "game_profiles":
            v = game_profiles.clean_all(v) if isinstance(v, dict) else None
            ok = v is not None
        elif key == "overlay_corner":
            ok = v in corners
        elif key == "game_cpu_max_pct":
            ok = _is_num(v) and (v == 0 or 50 <= v <= 100)
            v = int(v) if ok else None
        elif key == "game_cpu_cap_mhz":
            ok = _is_num(v) and (v == 0 or 1000 <= v <= 6000)
            v = int(v) if ok else None
        elif isinstance(default, bool):
            ok = isinstance(v, bool)
        elif key in RANGES:
            lo, hi = RANGES[key]
            ok = _is_num(v)
            if ok:
                v = type(default)(max(lo, min(hi, v)))
        elif key in STR_LISTS or isinstance(default, list):
            ok = isinstance(v, list) and all(isinstance(x, str) for x in v) if key in STR_LISTS else isinstance(v, list)
        elif isinstance(default, str):
            ok = isinstance(v, str)
        if not ok:
            v = copy.deepcopy(default)
        if s.get(key, default) != v:
            bad.append(key)
            if not only_additions(s.get(key, default), v):
                damaged.append(key)
        s[key] = v
    if "game_dirs" in s and not (isinstance(s["game_dirs"], list) and all(isinstance(x, str) for x in s["game_dirs"])):
        s["game_dirs"] = []
        bad.append("game_dirs")
    if damaged:
        log.warning("settings: reset/adjusted invalid values: %s", ", ".join(damaged))
    return s, bad
