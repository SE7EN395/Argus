"""MSI Afterburner curve management for the GPU tab (list, build, apply, benchmark).

Profiles live in Afterburner's NVIDIA profile file. Slot 5 is used for curves made in
this app, and Slot 1 is expected to hold the stock curve. The other slots are the user's own.
"""
import atexit
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

from argus import curve_tool as ct
from argus.app_paths import DATA_DIR
from argus.control_constants import AFTERBURNER_EXE

BENCH_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpu_bench.py")

log = logging.getLogger("argus")
NO_WINDOW = 0x08000000
AB_EXE = AFTERBURNER_EXE
CUSTOM_SLOT = 5
# NVIDIA PCI device ids whose custom-curve limits (clock offset, voltage caps) have been tried on the hardware.
TESTED_GPUS = frozenset({"2D98"})       # GeForce RTX 5050 Laptop
UNTESTED_TEXT = ("Custom curves are only offered on GPUs they have been tested on, and this one has not been. "
                 "Make your curve in Afterburner and choose it above.")


def _system32():
    """The real System32 folder (not taken from the environment)."""
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260):
            return buf.value
    except Exception:
        pass
    return r"C:\Windows\System32"


SYS32 = _system32()
TASKKILL = os.path.join(SYS32, "taskkill.exe")
TASKLIST = os.path.join(SYS32, "tasklist.exe")
CMD_TIMEOUT_S = 20


def _interpreter():
    """The interpreter that is already running us (python.exe next to pythonw.exe, so output is captured)."""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        alt = exe[:-11] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


PY = _interpreter()
_ab_ours = False            # Afterburner was started by apply_profile (not by the user)
_bench_lock = threading.Lock()
_bench_proc = None
_bench_cancelled = False
NAMES = {1: "Stock", 2: "Slot 2", 3: "Slot 3", 4: "Slot 4", 5: "Custom"}


def available():
    try:
        return os.path.exists(AB_EXE) and bool(ct.cfg_path())
    except Exception:
        return False


def device_id():
    """PCI device id of the GPU whose Afterburner profile file would be written, or None. Read from the file's
    name, so the GPU is not woken."""
    try:
        m = re.search(r"VEN_10DE&DEV_([0-9A-F]{4})", os.path.basename(ct.cfg_path()), re.I)
    except Exception:
        return None
    return m.group(1).upper() if m else None


def custom_supported():
    return device_id() in TESTED_GPUS


def list_profiles():
    """[(slot, name, summary-dict)] for slots that hold a curve."""
    out = []
    cp = ct.load()
    for slot in range(1, 6):
        sec = f"Profile{slot}"
        if cp.has_section(sec) and cp[sec].get("VFCurve"):
            try:
                out.append((slot, NAMES.get(slot, sec), ct.summary(cp[sec]["VFCurve"])))
            except Exception:
                log.exception("bad curve in %s", sec)
    return out


def build_custom(offset_mhz, cap_mv, base="Startup"):
    """Write a +offset curve flattened at cap_mv into the custom slot. Returns its summary."""
    if not custom_supported():
        raise ValueError("custom curves have not been tested on this GPU")
    cp = ct.load()
    if not (cp.has_section(base) and cp[base].get("VFCurve")):
        base = "Startup"
    curve, _ = ct.build(cp, int(offset_mhz), int(cap_mv), base=base)
    ref = cp[base]
    ct.write_profile(f"Profile{CUSTOM_SLOT}", curve, core_boost=ref["CoreClkBoost"], mem_boost=ref["MemClkBoost"])
    log.info("custom GPU curve +%s MHz @ %s mV saved to Profile%s", offset_mhz, cap_mv, CUSTOM_SLOT)
    return ct.summary(curve)


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=CMD_TIMEOUT_S)
    except (subprocess.SubprocessError, OSError):
        log.exception("command failed: %s", cmd[0])
        return None


def _ab_running():
    r = _run([TASKLIST, "/FI", "IMAGENAME eq MSIAfterburner.exe", "/NH"])
    return bool(r) and "msiafterburner.exe" in (r.stdout or "").lower()


def _kill_ab():
    _run([TASKKILL, "/F", "/IM", "MSIAfterburner.exe"])


def apply_profile(slot, keep_running=False, game_running=False):
    """Have Afterburner apply a profile. The curve stays in the driver after it exits.
    Skipped (returns False) while a game is running. An Afterburner the user opened is never closed:
    the profile is handed to that instance, and it is only closed here if this call started it."""
    global _ab_ours
    if game_running:
        log.info("Afterburner Profile%s not applied: a game is running", slot)
        return False
    already = _ab_running() and not _ab_ours
    if not already:
        _kill_ab()                                   # our own leftover instance, if any
        time.sleep(1)
    try:
        subprocess.Popen([AB_EXE, f"-Profile{slot}"], creationflags=NO_WINDOW)
    except OSError:
        log.exception("could not start Afterburner")
        return False
    if not already:
        _ab_ours = True
    time.sleep(8)
    if _ab_ours and not keep_running:
        _kill_ab()
        _ab_ours = False
    log.info("Afterburner Profile%s applied", slot)
    return True


def stop():
    """Terminate a running benchmark child (safe to call from anywhere, also at exit)."""
    global _bench_cancelled
    with _bench_lock:
        p = _bench_proc
        if p is not None and p.poll() is None:
            _bench_cancelled = True
            try:
                p.terminate()
                try:
                    p.wait(5)
                except subprocess.TimeoutExpired:
                    p.kill()
            except OSError:
                pass


atexit.register(stop)


def benchmark(label, seconds=60, progress=None):
    """Run the GPU stress/throughput test (gpu_bench.py). Returns the result dict."""
    out = os.path.join(DATA_DIR, "curve_results_app.jsonl")
    if progress:
        progress(f"Testing {label}: {seconds}s full GPU load…")
    global _bench_proc, _bench_cancelled
    stderr = ""
    rc = None
    try:
        with _bench_lock:
            _bench_cancelled = False
            _bench_proc = subprocess.Popen([PY, "-I", BENCH_SCRIPT, label, str(seconds), out],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           creationflags=NO_WINDOW)
            proc = _bench_proc
        try:
            _, stderr = proc.communicate(timeout=seconds + 240)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, stderr = proc.communicate()
            stderr = "benchmark timed out. " + (stderr or "")
        rc = proc.returncode
    except OSError as e:
        stderr = str(e)
    finally:
        with _bench_lock:
            cancelled = _bench_cancelled
            _bench_proc = None
    if cancelled:
        return {"label": label, "cancelled": True, "stable": False, "exception": "cancelled"}
    try:
        with open(out, encoding="utf-8") as f:
            last = json.loads(f.read().strip().splitlines()[-1])
    except Exception:
        last = {"label": label, "exception": (stderr or "no result")[-300:]}
    if rc != 0 and not last.get("exception"):
        last["exception"] = (stderr or "")[-300:] or "benchmark failed"
    last["stable"] = not (last.get("exception") or last.get("errors"))
    return last
