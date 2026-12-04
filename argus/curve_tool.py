"""Read/build/write MSI Afterburner V/F curves (Format=2) for an NVIDIA GPU.

Record layout (after 12-byte header): 127 x (float voltage_mV, float stock_MHz, float offset_MHz).
Effective clock at a point = stock + offset.
"""
import configparser
import datetime
import glob
import os
import shutil
import struct

from argus.app_paths import DATA_DIR

AB_DIR = r"C:\Program Files (x86)\MSI Afterburner"
HDR = 12
REC = 12
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
MAX_BACKUPS = 5
_backed_up = set()      # cfg paths already backed up in this process


def cfg_path():
    return glob.glob(AB_DIR + r"\Profiles\VEN_10DE*.cfg")[0]


def load():
    cp = configparser.ConfigParser(strict=False)
    cp.optionxform = str
    cp.read(cfg_path(), encoding="utf-8")
    return cp


def parse(hexstr):
    b = bytes.fromhex(hexstr)
    n = struct.unpack_from("<I", b, 4)[0]
    pts = [list(struct.unpack_from("<fff", b, HDR + REC * i)) for i in range(n)]
    return b, pts


def encode(template_bytes, pts):
    b = bytearray(template_bytes)
    for i, (v, f, o) in enumerate(pts):
        struct.pack_into("<fff", b, HDR + REC * i, v, f, o)
    return b.hex().upper()


def stock_points(cp):
    """Stock curve = Profile1 (all offsets 0)."""
    _, pts = parse(cp["Profile1"]["VFCurve"])
    return pts


def effective(pts):
    return [(v, f + o) for v, f, o in pts if v > 0]


def build(cp, offset_mhz, cap_mv, base="Startup"):
    """Shift the stock curve by offset_mhz up to cap_mv and flatten above it.

    Uses the base section's stock column (it matches [Defaults]) and the same flattening
    convention Afterburner wrote for the user's own curve: points above the cap keep their
    stored base frequency and get an offset that lands them exactly on the cap clock.
    """
    tmpl, pts = parse(cp[base]["VFCurve"])
    if cap_mv > 950:
        raise ValueError("voltage caps above 950 mV are not supported")
    cap_f = None
    for v, f, _ in pts:
        if 0 < v <= cap_mv:
            cap_f = f + offset_mhz
    out, prev = [], 0.0
    for v, f, _ in pts:
        if v <= cap_mv:
            target = max(f + offset_mhz, prev)
            prev = target
            out.append((v, f, target - f))
        else:
            out.append((v, f, cap_f - f))
    return encode(tmpl, out), cap_f


def summary(hexstr, cp=None):
    _, pts = parse(hexstr)
    eff = effective(pts)
    top = max(e for _, e in eff)
    vcap = min(v for v, e in eff if e >= top)
    pick = {v: e for v, e in eff}
    probe = {mv: round(pick.get(mv, 0)) for mv in (800, 850, 875, 900, 925, 950)}
    return {"peak_mhz": round(top), "peak_at_mv": round(vcap), "at_mv": probe}


def backup_once(path):
    """Before the first change to `path` in this process, keep a timestamped copy (newest MAX_BACKUPS kept)."""
    if path in _backed_up:
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stem = os.path.basename(path)
    shutil.copy2(path, os.path.join(BACKUP_DIR, f"{stem}.{datetime.datetime.now():%Y%m%d-%H%M%S}.bak"))
    _backed_up.add(path)
    for old in sorted(glob.glob(os.path.join(glob.escape(BACKUP_DIR), glob.escape(stem) + ".*.bak")))[:-MAX_BACKUPS]:
        try:
            os.remove(old)
        except OSError:
            pass


def write_atomic(path, text, newline="\r\n"):
    """Write text to a temp file next to `path`, then replace it, so a crash never leaves a half file."""
    tmp = path + ".argus.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_profile(slot_name, curve_hex, core_boost=None, mem_boost=None):
    """Rewrite one [ProfileN] section in place, keeping everything else byte-for-byte."""
    path = cfg_path()
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    src = load()
    base = src["Profile1"]
    section = [f"[{slot_name}]", "Format=2",
               f"CoreClkBoost={core_boost if core_boost is not None else base.get('CoreClkBoost', '0')}",
               f"VFCurve={curve_hex}",
               f"MemClkBoost={mem_boost if mem_boost is not None else base.get('MemClkBoost', '0')}"]
    out, i, replaced = [], 0, False
    while i < len(lines):
        if lines[i].strip() == f"[{slot_name}]":
            i += 1
            while i < len(lines) and not lines[i].startswith("["):
                i += 1
            out.extend(section)
            replaced = True
            continue
        out.append(lines[i])
        i += 1
    if not replaced:
        # insert before [Settings] if present, else append
        idx = next((k for k, l in enumerate(out) if l.strip() == "[Settings]"), len(out))
        out[idx:idx] = section
    backup_once(path)
    write_atomic(path, "\n".join(out) + "\n")
