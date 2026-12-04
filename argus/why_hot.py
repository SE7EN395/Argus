"""'Why is it hot?': which programs are using the CPU when the heat guard steps in.

The pure parts (top_processes, advice_for, format_report, format_log) take plain data, so tests never
touch real processes. sample_cpu_times() is the only function that talks to psutil; it costs about
0.4 s per call, so it must run on a worker thread, never on the control tick.
"""
import fnmatch
import os
import time

MIN_SHARE = 3.0        # % of the whole CPU a program needs to be named
TOP_N = 3
INTERVAL_S = 2.0       # time between the two snapshots

# Names that are not "programs using the CPU" (lower case): the idle counter, and Argus itself.
IGNORED_NAMES = frozenset({"system idle process", "idle", "argus.exe"})

_DEFENDER = "Windows Defender is scanning; this is temporary"
_UPDATE = "Windows Update is installing; this is temporary"
_INDEX = "Windows is indexing files; this is temporary"
_BROWSER = "browser tabs; try closing heavy tabs"
_INSTALLER = "an installer or unpacker is running; it should finish by itself"
_GENERIC = "if you do not need it right now, closing it will cool the CPU"

_EXACT = {
    "msmpeng.exe": _DEFENDER, "mpdefendercoreservice.exe": _DEFENDER,
    "tiworker.exe": _UPDATE, "trustedinstaller.exe": _UPDATE, "waasmedicagent.exe": _UPDATE,
    "searchindexer.exe": _INDEX, "searchprotocolhost.exe": _INDEX,
    "onedrive.exe": "OneDrive is syncing files; this is temporary",
    "chrome.exe": _BROWSER, "msedge.exe": _BROWSER, "firefox.exe": _BROWSER,
    "setup.exe": _INSTALLER, "msiexec.exe": _INSTALLER,
}
_PATTERNS = ("*.tmp", "*setup*.exe", "*install*.exe", "*unpack*", "*extract*", "7z*.exe", "winrar.exe",
             "winzip*.exe", "unrar.exe")


def advice_for(name):
    """One short sentence on what a process named `name` is, or a generic hint."""
    n = (name or "").strip().lower()
    if n in _EXACT:
        return _EXACT[n]
    if any(fnmatch.fnmatch(n, p) for p in _PATTERNS):
        return _INSTALLER
    return _GENERIC


def top_processes(snap1, snap2, ncpu, dt, ignore_pids=None, min_share=MIN_SHARE, n=TOP_N):
    """Busiest programs between two snapshots {pid: (name, cpu_seconds_total)} taken `dt` seconds apart.
    Several processes with one name (a browser) are added up. share = percent of the machine's whole CPU
    capacity (ncpu cores). Returns [{'name', 'share', 'advice'}] sorted busiest first, only those at or above
    `min_share`, at most `n`. The idle counter, Argus itself and processes that appeared in between are skipped."""
    if not snap1 or not snap2 or not dt or dt <= 0 or not ncpu or ncpu <= 0:
        return []
    skip = set(ignore_pids) if ignore_pids is not None else {os.getpid()}
    used = {}
    for pid, (name, secs) in snap2.items():
        before = snap1.get(pid)
        if pid in skip or before is None or before[0] != name or not name:
            continue
        if name.strip().lower() in IGNORED_NAMES:
            continue
        delta = float(secs) - float(before[1])
        if delta > 0:
            used[name] = used.get(name, 0.0) + delta
    rows = []
    for name, delta in used.items():
        share = delta / (dt * ncpu) * 100.0
        if share >= min_share:
            rows.append({"name": name, "share": share, "advice": advice_for(name)})
    rows.sort(key=lambda r: (-r["share"], r["name"].lower()))
    return rows[:max(0, int(n))]


def format_log(rows):
    """'MsMpEng.exe 62% (Windows Defender ...), chrome.exe 14% (...)' for the log."""
    return ", ".join(f"{r['name']} {r['share']:.0f}% ({r['advice']})" for r in rows)


def format_report(rows):
    """The text of the extra alert."""
    if not rows:
        return ""
    parts = "; ".join(f"{r['name']} ({r['share']:.0f}%): {r['advice']}" for r in rows)
    return f"Using the CPU right now: {parts}."


def sample_cpu_times():
    """{pid: (name, cpu_seconds)} for every process (psutil; ~0.4 s). Worker thread only."""
    import psutil
    snap = {}
    for p in psutil.process_iter(["name", "cpu_times"]):
        try:
            ct = p.info.get("cpu_times")
            name = p.info.get("name")
            if ct is None or not name:
                continue
            snap[p.pid] = (name, ct.user + ct.system)
        except Exception:
            continue
    return snap


def measure(sampler, ncpu, min_share=MIN_SHARE, n=TOP_N, interval=INTERVAL_S, sleep=time.sleep,
            clock=time.monotonic):
    """Two snapshots `interval` s apart, then top_processes. `sampler`, `sleep` and `clock` are injectable."""
    s1, t1 = sampler(), clock()
    sleep(interval)
    s2, t2 = sampler(), clock()
    return top_processes(s1, s2, ncpu, t2 - t1, min_share=min_share, n=n)
