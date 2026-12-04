"""Frames per second for the running game, measured with PresentMon.

PresentMon (Intel, open source; signed copies ship with the AMD and NVIDIA drivers) listens to Windows'
own frame-presentation events (ETW). Nothing is injected into the game, so it is safe with anti-cheat.
Argus runs elevated, which PresentMon needs to follow games by process name reliably.

One PresentMon process runs only while a game is detected, and only for that game's processes.
"""
import collections
import ctypes
import logging
import os
import subprocess
import threading
import time

import psutil

log = logging.getLogger("argus")

CANDIDATES = (
    r"C:\Program Files\AMD\CNext\CNext\PresentMon-x64.exe",                    # ships with the AMD driver
    r"C:\Program Files\NVIDIA Corporation\FrameViewSDK\bin\PresentMon_x64.exe",
)
SESSION = "ArgusFPS"
NO_WINDOW = 0x08000000
WINDOW_MS = 1000.0      # FPS = frames in the most recent second of frame times
STALE_S = 3.0           # no frames for this long: no reading (paused, minimised, loading). PresentMon's
                        # output arrives in bursts through the pipe, so this allows for ~2.5 s gaps
FRAME_COLUMNS = ("FrameTime", "MsBetweenPresents")    # PresentMon 2.x, then 1.x name


def find_presentmon():
    for p in CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def _logman_path():
    """Absolute path of logman.exe (this process is elevated: no PATH lookups)."""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 520)
        base = buf.value if 0 < n < 520 else r"C:\Windows\System32"
    except Exception:
        base = r"C:\Windows\System32"
    return os.path.join(base, "logman.exe")


def safe_names(names):
    """Process names that are safe to hand to PresentMon: a name starting with '-' could be parsed as one of
    its own options."""
    return tuple(sorted({n.lower() for n in names if n and not n.startswith("-")}))


def foreground_process_name():
    """Exe name of the window in front (for games found only as 'a full-screen app')."""
    try:
        u32 = ctypes.windll.user32
        pid = ctypes.c_ulong()
        u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(pid))
        return psutil.Process(pid.value).name() if pid.value else None
    except Exception:
        return None


def fps_from(frame_times_ms):
    """FPS over the most recent WINDOW_MS of frame times (newest last), or None without enough data."""
    total, n = 0.0, 0
    for ft in reversed(frame_times_ms):
        total += ft
        n += 1
        if total >= WINDOW_MS:
            break
    if n < 2 or total <= 0:
        return None
    return n * 1000.0 / total


class FpsMeter:
    def __init__(self, exe=None, spawn=None):
        self.exe = find_presentmon() if exe is None else exe
        self._spawn = spawn or self._default_spawn
        self._proc = None
        self._targets = ()
        self._lock = threading.Lock()
        self._apps = {}              # app name -> {"ft": deque of frame times, "arr": deque of arrival times}
        self._gen = 0
        self._cleanup = None         # background thread finishing the last stop (process wait + logman)
        if not self.exe:
            log.info("FPS: PresentMon not found, FPS will not be shown")

    @property
    def available(self):
        return bool(self.exe)

    def follow(self, names):
        """Measure these process names; an empty set stops measuring. Restarts PresentMon only when the
        set of names changes (e.g. a launcher first, then the real game)."""
        names = safe_names(names)
        if names == self._targets:
            return
        self.stop()
        self._targets = names
        if not (names and self.exe):
            return
        self._wait_cleanup(1.5)      # the old trace session must be gone before a new one of the same name starts
        try:
            proc = self._spawn(self.exe, names)
        except Exception:
            log.exception("FPS: could not start PresentMon")
            proc = None
        if proc is None:
            return
        self._proc = proc
        gen = self._gen
        threading.Thread(target=self._read, args=(proc, gen), name="fps-reader", daemon=True).start()
        log.info("FPS: measuring %s", ", ".join(names))

    @staticmethod
    def _default_spawn(exe, names):
        if os.environ.get("ARGUS_DRY_RUN") == "1":
            return None
        args = [exe]
        for n in names:                      # names never start with '-' (see safe_names)
            args += ["--process_name", n]
        args += ["--output_stdout", "--no_console_stats", "--stop_existing_session", "--session_name", SESSION]
        return subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                text=True, bufsize=1, creationflags=NO_WINDOW)

    def _read(self, proc, gen):
        try:
            header = (proc.stdout.readline() or "").strip().split(",")
            ti = next((header.index(c) for c in FRAME_COLUMNS if c in header), None)
            ai = header.index("Application") if "Application" in header else None
            if gen != self._gen:
                return                     # stopped before any frame arrived (nothing was drawing)
            if ti is None:
                log.warning("FPS: unexpected PresentMon output: %s", ",".join(header)[:120])
                return
            for line in proc.stdout:
                if gen != self._gen:
                    break
                parts = line.rstrip("\r\n").split(",")
                if len(parts) <= ti:
                    continue
                try:
                    ft = float(parts[ti])
                except ValueError:
                    continue
                if not 0 < ft < 10000:
                    continue
                app = parts[ai].lower() if ai is not None and len(parts) > ai else "?"
                now = time.monotonic()
                with self._lock:
                    a = self._apps.get(app)
                    if a is None:
                        a = self._apps[app] = {"ft": collections.deque(maxlen=2000),
                                               "arr": collections.deque(maxlen=2000)}
                    a["ft"].append(ft)
                    a["arr"].append(now)
        except Exception:
            if gen == self._gen:
                log.exception("FPS reader failed")

    def value(self):
        """Current FPS of the busiest measured process, or None."""
        now = time.monotonic()
        with self._lock:
            best_app, best_recent = None, 0
            for app, a in self._apps.items():
                if not a["arr"] or now - a["arr"][-1] > STALE_S:
                    continue
                recent = sum(1 for t in reversed(a["arr"]) if now - t <= STALE_S)
                if recent > best_recent:
                    best_app, best_recent = app, recent
            if best_app is None:
                return None
            return fps_from(list(self._apps[best_app]["ft"]))

    def _wait_cleanup(self, timeout):
        t = self._cleanup
        if t is not None and t.is_alive():
            t.join(timeout)

    def stop(self):
        """Stops measuring. Never blocks for long: the process is told to end here, the slow part (waiting for
        it, ending its trace session) runs on a background thread."""
        self._gen += 1
        proc, self._proc = self._proc, None
        self._targets = ()
        with self._lock:
            self._apps.clear()
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            self._wait_cleanup(0.5)          # a previous cleanup is normally long finished
            # Non-daemon on purpose: at app exit Python waits for it, so the trace session is really ended.
            t = threading.Thread(target=self._finish_stop, args=(proc,), name="fps-cleanup")
            self._cleanup = t
            t.start()
            log.info("FPS: stopped")

    def _finish_stop(self, proc):
        try:
            proc.wait(3)
        except Exception:
            try:
                proc.kill()
                proc.wait(2)
            except Exception:
                pass
        if os.environ.get("ARGUS_DRY_RUN") != "1" and self._proc is None:
            # A killed PresentMon leaves its Windows trace session running: end it too. (Skipped when a new
            # measurement already started: it replaces the old session itself via --stop_existing_session.)
            try:
                subprocess.run([_logman_path(), "stop", SESSION, "-ets"], capture_output=True,
                               creationflags=NO_WINDOW, timeout=10)
            except Exception:
                log.debug("logman stop failed", exc_info=True)
