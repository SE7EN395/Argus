"""The summary behind "Copy diagnostics": what someone needs to help with a problem or a new laptop model.

It is made to be pasted into a public GitHub issue, so it holds only chosen facts, and every line taken from the
log is scrubbed of folders, user and PC names, e-mail addresses and program names.
"""
import os
import platform
import re

from argus import cpu_info
from argus.version import __version__

MAX_PROBLEMS = 20
MAX_LINE = 200
LOG_BYTES = 600_000             # the end of the log is enough
SETTINGS = ("mode", "cooler_idle", "heat_guard", "battery_mode", "battery_refresh", "nvidia_sleep", "monitor_gpu")
# Programs whose names say nothing about the person using the PC.
KNOWN_PROGRAMS = {"argus", "python", "pythonw", "powershell", "powercfg", "tasklist", "taskkill", "schtasks",
                  "explorer", "logman", "msiafterburner", "presentmon-x64", "presentmon_x64"}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PATH = re.compile(r"(?:(?<![A-Za-z])[A-Za-z]:[\\/]|\\\\)[^\"'\r\n<>|]*")      # to the end of the line or quote
_SID = re.compile(r"\bS-1-\d+(?:-\d+){2,}")
_GUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")
_QUOTED_PROGRAM = re.compile(r"(['\"])[^'\"\r\n]*\.exe\1", re.I)
_PROGRAM = re.compile(r"[^\s\"'\\/:;,=()<>|]+\.exe\b", re.I)
_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (\w+) (.*)$")
_EXCEPTION = re.compile(r"^[\w.]*(?:Error|Exception|error)\b")


def pc_names():
    """Names that identify this user or PC. Very short ones would match ordinary words."""
    profile = os.path.basename(os.environ.get("USERPROFILE", "").rstrip("\\/"))
    names = {os.environ.get("USERNAME", ""), os.environ.get("COMPUTERNAME", ""), profile}
    return sorted((n for n in names if len(n) >= 3), key=len, reverse=True)


def scrub(text, names=None):
    text = _EMAIL.sub("<email>", text)
    text = _PATH.sub("<path>", text)
    text = _SID.sub("<id>", text)
    text = _GUID.sub("<id>", text)
    text = _QUOTED_PROGRAM.sub(r"\1<program>\1", text)

    def program(m):
        return m.group() if m.group()[:-4].lower() in KNOWN_PROGRAMS else "<program>"
    text = _PROGRAM.sub(program, text)
    for name in pc_names() if names is None else names:
        text = re.sub(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", "<name>", text, flags=re.I)
    return text


def read_log(path):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - LOG_BYTES))
            return f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def problems(lines):
    """Warnings and errors, newest first, repeats counted: [(last time, level, text, count)]."""
    entries = []
    current = None
    for line in lines:
        m = _LINE.match(line)
        if m:
            when, level, text = m.groups()
            current = None
            if level in ("WARNING", "ERROR", "CRITICAL"):
                if text.startswith("ALERT "):
                    text = text.split(": ", 1)[0]       # the title only: the message can name programs
                current = [when, level, text, ""]
                entries.append(current)
        elif current is not None and _EXCEPTION.match(line):
            current[3] = line                           # the last one of a traceback says what went wrong
    seen = {}
    for when, level, text, error in entries:
        full = text + (f" [{error}]" if error else "")
        key = (level, re.sub(r"\d+(?:\.\d+)?", "#", full))
        count = seen.pop(key)[3] if key in seen else 0
        seen[key] = (when, level, full, count + 1)      # re-inserted, so the order is by last appearance
    return list(seen.values())[::-1][:MAX_PROBLEMS]


def _last(lines, start):
    for line in reversed(lines):
        m = _LINE.match(line)
        if m and m.group(3).startswith(start):
            return m.group(3)
    return None


def report(support, features, state, settings, log_path, names=None):
    """The text for the clipboard. `state` is the controller's snapshot; any part of it may be missing."""
    lines = read_log(log_path)

    def value(key):
        v = state.get(key)
        return "?" if v is None else v

    out = [f"Argus {__version__}",
           f"Windows: {platform.release()} ({platform.version()}), Python {platform.python_version()}",
           f"Laptop: {support.product or '?'} | board {support.board or '?'} | {support.cpu_vendor or '?'} | "
           f"{support.status}" + (" (control allowed)" if support.confirmed else ""),
           f"CPU: {cpu_info.name() or '?'}, base {cpu_info.base_mhz() or '?'} MHz",
           f"GPU: {value('gpu_name')}",
           "", "Found on this PC:"]
    out += [f"  {part}: {what}" for part, what in features.summary(support)]
    out += ["", "Right now:",
            f"  CPU {value('cpu')} C (sensor {value('cpu_source')}), GPU {value('gpu')} C, "
            f"fans {value('fan1')}/{value('fan2')}",
            f"  on battery {value('on_battery')}, game mode {value('boosting')}, CPU cap {value('cap_mhz')} MHz, "
            f"maximum processor state {value('max_state')}",
            "Settings: " + ", ".join(f"{k}={settings.get(k)}" for k in SETTINGS if k in settings)]
    sensor = _last(lines, "CPU sensor")
    if sensor:
        out.append(sensor[:MAX_LINE])
    out += ["", "Recent warnings and errors in the log (newest first):"]
    found = problems(lines)
    out += [f"  {when} {level} x{count}: {scrub(text, names)[:MAX_LINE]}" for when, level, text, count in found]
    if not found:
        out.append("  none")
    return scrub("\n".join(out), names) + "\n"
