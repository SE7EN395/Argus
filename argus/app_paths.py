"""Where Argus lives and keeps its data. Standard library only."""
import ctypes
import os


def _win_dir(fn_name, fallback):
    """Windows / System32 directory straight from the OS (never from the environment)."""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = getattr(ctypes.windll.kernel32, fn_name)(buf, 520)
        if 0 < n < 520:
            return buf.value
    except Exception:
        pass
    return fallback


def system32():
    return _win_dir("GetSystemDirectoryW", r"C:\Windows\System32")


APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # holds argus.pyw and argus.ico
LAUNCHER = os.path.join(APP_DIR, "argus.pyw")
APPDATA = os.environ.get("APPDATA", APP_DIR)
DATA_DIR = os.path.join(APPDATA, "Argus")
os.makedirs(DATA_DIR, exist_ok=True)
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
LOG_PATH = os.path.join(DATA_DIR, "log.txt")
STATE_PATH = os.path.join(DATA_DIR, "lowered_refresh.txt")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
