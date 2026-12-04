"""Detect whether a game is running.

A process counts as a game when its .exe lives inside a game library folder
(Steam libraries, EA/Epic/Xbox/Ubisoft/Riot folders, installed publisher titles, the user's own
game folders) or its name is in the user's custom list. A full-screen Direct3D app also counts.
"""
import ctypes
import os
import re
import time
import winreg

import psutil

EXCLUDE_DIRS = {"steamworks shared", "steam controller configs", "steamvr"}
EXCLUDE_NAME = re.compile(r"(crash|report|setup|install|unins|redist|vcredist|dxsetup|"
                          r"easyanticheat_setup|updater|bootstrap|quicksfv|repack|[-_ ]launcher\.exe|"
                          r"^crs-handler\.exe$)", re.I)
# Helper folders inside a game's folder: anything run from them is a tool, not the game, and must not
# switch Game Boost on.
EXCLUDE_SUBDIRS = {"_redist", "redist", "_commonredist", "commonredist", "__installer", "installers",
                   "_installer", "directx", "vcredist", "support"}

DEFAULT_ROOTS = [
    r"C:\Program Files\EA Games",
    r"C:\Program Files (x86)\Origin Games",
    r"C:\Program Files\Epic Games",
    r"C:\XboxGames",
    r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\games",
    r"C:\Riot Games",
]


def _steam_libraries():
    roots = []
    steam = None
    for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
        try:
            with winreg.OpenKey(hive, key) as k:
                for name in ("SteamPath", "InstallPath"):
                    try:
                        steam = winreg.QueryValueEx(k, name)[0]
                        break
                    except OSError:
                        pass
        except OSError:
            pass
        if steam:
            break
    steam = steam or r"C:\Program Files (x86)\Steam"
    paths = {os.path.normpath(steam)}
    try:
        with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), encoding="utf-8") as f:
            for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                paths.add(os.path.normpath(m.group(1).replace("\\\\", "\\")))
    except OSError:
        pass
    for p in paths:
        roots.append(os.path.join(p, "steamapps", "common"))
    return roots


def _installed_game_dirs():
    """InstallLocation of uninstall entries from game publishers (e.g. EA SPORTS FC)."""
    dirs = []
    publishers = re.compile(r"electronic arts|ea sports|valve|epic games|ubisoft|riot|rockstar|"
                            r"activision|blizzard|bethesda|cd projekt|2k|bandai|capcom|square enix", re.I)
    for hive, base in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                       (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")):
        try:
            with winreg.OpenKey(hive, base) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    try:
                        with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sub:
                            vals = {}
                            for name in ("DisplayName", "Publisher", "InstallLocation"):
                                try:
                                    vals[name] = str(winreg.QueryValueEx(sub, name)[0])
                                except OSError:
                                    vals[name] = ""
                    except OSError:
                        continue
                    loc = vals["InstallLocation"].strip().strip('"')
                    name = vals["DisplayName"]
                    if not loc or not os.path.isdir(loc):
                        continue
                    if publishers.search(vals["Publisher"]) or re.search(r"\bEA SPORTS\b|\bFC \d+", name):
                        # Skip the launchers themselves.
                        if re.search(r"\b(EA app|Steam|Epic Games Launcher|Ubisoft Connect)\b", name, re.I):
                            continue
                        dirs.append(loc)
        except OSError:
            pass
    return dirs


def folder_problem(path):
    """Why `path` is too broad to be a game folder (everything inside would count as a game), or None."""
    def norm(x):
        return os.path.normcase(os.path.abspath(x)).rstrip(os.sep)
    p = norm(path)
    if not os.path.splitdrive(p)[1].strip(os.sep):
        return "A whole drive is too broad. Choose the folder your games are in."
    windows = norm(os.environ.get("SystemRoot") or r"C:\Windows")
    home = norm(os.path.expanduser("~"))
    broad = {windows, home}
    for base in (home, os.path.join(home, "OneDrive")):
        broad.update(norm(os.path.join(base, d)) for d in ("Desktop", "Documents", "Downloads"))
    broad.add(norm(os.path.join(home, "OneDrive")))
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA", "TEMP"):
        if os.environ.get(var):
            broad.add(norm(os.environ[var]))
    if os.environ.get("LOCALAPPDATA"):
        broad.add(norm(os.path.join(os.environ["LOCALAPPDATA"], "Programs")))
    # The folder itself, or any folder that contains one of them. Folders further inside are fine.
    if p.startswith(windows + os.sep) or any(b == p or b.startswith(p + os.sep) for b in broad):
        return "That folder holds more than games. Choose the folder your games are in."
    return None


def _main_exe(folder, max_depth=4, max_files=20000):
    """The largest program below `folder` that doesn't look like an installer or helper, or None."""
    best, size, seen = None, -1, 0
    base = folder.rstrip(os.sep).count(os.sep)
    for here, dirs, files in os.walk(folder):
        deep = here.rstrip(os.sep).count(os.sep) - base >= max_depth
        dirs[:] = [] if deep else [d for d in dirs if d.lower() not in EXCLUDE_SUBDIRS]
        for f in files:
            seen += 1
            if f.lower().endswith(".exe") and not EXCLUDE_NAME.search(f):
                path = os.path.join(here, f)
                try:
                    n = os.path.getsize(path)
                except OSError:
                    continue
                if n > size:
                    best, size = path, n
        if seen > max_files:
            break
    return best


def find_games(folder):
    """[(name, exe path)] for the games in a folder: one per subfolder, plus programs directly inside."""
    found = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
    except OSError:
        return found
    for e in entries:
        low = e.name.lower()
        if e.is_dir():
            if low in EXCLUDE_DIRS or low in EXCLUDE_SUBDIRS:
                continue
            exe = _main_exe(e.path)
            if exe:
                found.append((e.name, exe))
        elif low.endswith(".exe") and not EXCLUDE_NAME.search(e.name):
            found.append((os.path.splitext(e.name)[0], e.path))
    return found


def _is_fullscreen_d3d():
    state = ctypes.c_int(0)
    try:
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
            return state.value == 3  # QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        pass
    return False


class GameDetector:
    RESCAN_ROOTS_S = 300

    def __init__(self, extra_exes=(), extra_dirs=(), detect_fullscreen=True):
        self.extra_exes = {e.lower() for e in extra_exes}
        self.extra_dirs = list(extra_dirs)
        self.detect_fullscreen = detect_fullscreen
        self._roots = []
        self._roots_t = float("-inf")     # scan on the first roots() call (monotonic() is small after boot)
        self._cache = {}            # pid -> (process name, is a game)
        self.last_names = set()

    def configure(self, extra_exes=None, extra_dirs=None, detect_fullscreen=None):
        if extra_exes is not None:
            self.extra_exes = {e.lower() for e in extra_exes}
        if extra_dirs is not None:
            self.extra_dirs = list(extra_dirs)
            self._roots_t = float("-inf")
        if detect_fullscreen is not None:
            self.detect_fullscreen = detect_fullscreen

    def roots(self):
        if time.monotonic() - self._roots_t > self.RESCAN_ROOTS_S:
            roots = set()
            for r in DEFAULT_ROOTS + _steam_libraries() + _installed_game_dirs() + self.extra_dirs:
                if r and os.path.isdir(r):
                    roots.add(os.path.normcase(os.path.normpath(r)) + os.sep)
            if sorted(roots) != self._roots:
                self._cache.clear()         # library folders changed: re-judge every process
            self._roots = sorted(roots)
            self._roots_t = time.monotonic()
        return self._roots

    def _game_for_path(self, exe):
        p = os.path.normcase(os.path.normpath(exe))
        for root in self.roots():
            if p.startswith(root):
                parts = p[len(root):].split(os.sep)
                first = parts[0]
                if first in EXCLUDE_DIRS or any(part in EXCLUDE_SUBDIRS for part in parts[1:-1]):
                    return None
                return first
        return None

    def find(self):
        """Returns a display name of the running game, or None.

        Looking up a process's exe path is the expensive part, so it is done once per process
        (cached by PID, re-checked if the PID is reused by a different name)."""
        found, seen, names = None, set(), set()
        for proc in psutil.process_iter(["name"]):
            pid, name = proc.pid, (proc.info.get("name") or "")
            seen.add(pid)
            if name.lower() in self.extra_exes:
                found = found or name
                names.add(name.lower())
                continue
            cached = self._cache.get(pid)
            if cached is None or cached[0] != name:
                is_game = False
                if not EXCLUDE_NAME.search(name):
                    try:
                        exe = proc.exe()
                    except psutil.Error:
                        exe = None
                    is_game = bool(exe) and bool(self._game_for_path(exe))
                cached = self._cache[pid] = (name, is_game)
            if cached[1]:
                found = found or name
                names.add(name.lower())
        self.last_names = names           # every game-like process seen (profiles match on any of them)
        for pid in [p for p in self._cache if p not in seen]:
            del self._cache[pid]
        if found:
            return found
        if self.detect_fullscreen and _is_fullscreen_d3d():
            return "full-screen app"
        return None
