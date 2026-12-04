"""The settings file: defaults, loading and saving, and the names the window shares."""
import json
import logging
import os
import time

from argus import cpu_info
from argus import settings_check
from argus.app_paths import SETTINGS_PATH
from argus.control_constants import MODE_AUTO, MODE_BIOS, MODE_MANUAL, MODE_TARGET
from argus.hp_bios import LEVEL_MAX
from argus.overlay import CORNERS

log = logging.getLogger("argus")


MAX_RPM = LEVEL_MAX * 100
CURVE_TEMPS = [45, 55, 65, 75, 85]
DEFAULTS = {
    "mode": MODE_AUTO,
    "curve": [[45, 2000], [55, 2800], [65, 3600], [75, 4500], [85, 5500]],
    "manual": [3000, 3000],
    "link_manual": True,
    "monitor_gpu": True,
    "close_to_tray": True,
    "game_boost": True,
    "game_fan": "max",
    "game_perf": True,
    "game_exes": [],
    "game_dirs": [],           # the user's own game folders
    "folders_notice": False,   # set on upgrade: the user should check their game folders
    "game_fullscreen": False,
    "game_afterburner": False,
    "afterburner_profile": 1,
    "afterburner_base": "Startup",   # Afterburner section a custom curve takes its clocks from
    "battery_mode": True,
    "battery_refresh": True,
    "battery_hz": 60,
    "battery_game_warning": True,
    "game_cpu_cap_mhz": 0,
    "game_cpu_max_pct": 100,
    "heat_guard": True,
    "heat_guard_c": 92,
    "heat_guard_floor_mhz": cpu_info.default_floor_mhz(),
    "cooler_idle": False,
    "idle_max_pct": 99,
    "nvidia_sleep": True,
    "ac_max_refresh": True,
    "alerts_enabled": True,
    "show_report": True,
    "curve_gpu": [[45, 2000], [55, 2800], [65, 3600], [75, 4500], [85, 5500]],
    "fans_linked": True,
    "ctrl_tau": 2.5,
    "ramp_down": 1,
    "hysteresis": 3,
    "ppt_lead_c": 6,
    "game_governor": True,
    "temp_limit_c": 88,
    "cap_floor_mhz": cpu_info.default_floor_mhz(),
    "game_profiles": {},
    "target_temp_c": 80,
    "omen_key": True,
    "overlay_enabled": True,
    "overlay_corner": "Top left",
    "unverified_ok": "",       # board id of an untested Victus the user allowed Argus to control
    "welcome_done": False,     # the first-run setup was finished or skipped
    "settings_version": 1,
}
MODE_LABELS = {MODE_BIOS: "HP Default", MODE_AUTO: "Auto", MODE_MANUAL: "Manual", MODE_TARGET: "Target"}
LABEL_MODES = {v: k for k, v in MODE_LABELS.items()}
TABS = ("Fans", "Game", "Profiles", "GPU", "Battery", "History", "Settings")


def _keep_corrupt_settings():
    """settings.json exists but is unreadable: keep a copy before defaults get saved over it."""
    try:
        import shutil
        dest = f"{SETTINGS_PATH}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(SETTINGS_PATH, dest)
        log.error("settings.json is corrupt; copy kept at %s", dest)
    except OSError:
        log.exception("could not keep a copy of the corrupt settings file")


def load_settings():
    s = json.loads(json.dumps(DEFAULTS))
    loaded_from_disk = None
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            loaded_from_disk = loaded
            s.update(loaded)
        else:
            _keep_corrupt_settings()
    except ValueError:
        _keep_corrupt_settings()
    except OSError:
        pass
    s, _ = settings_check.sanitize(s, DEFAULTS, MAX_RPM, CORNERS)
    s = settings_check.upgrade(loaded_from_disk, s)
    settings_check.persist_migration(SETTINGS_PATH, loaded_from_disk, s, save_settings)
    return s


def save_settings(s):
    try:
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)       # atomic: a crash can't leave a half-written file
    except OSError:
        log.exception("save settings failed")
