"""Game session recording: stats + a compact timeline, saved as JSON per session."""
import csv
import datetime
import json
import logging
import os
import re
import time

log = logging.getLogger("argus")

TIMELINE_EVERY_S = 2.0
MIN_SESSION_S = 30            # ignore launchers that open and close immediately
CPU_LIMIT_C = 98              # Ryzen holds ~100 C at its limit
GPU_HOT_C = 87
MAX_PLAUSIBLE_W = 400       # cpu_w / gpu_w above this is a sensor glitch
MAX_PLAUSIBLE_MHZ = 4000    # gpu_mhz above this is a sensor glitch


class _Stat:
    __slots__ = ("n", "sum", "max")

    def __init__(self):
        self.n, self.sum, self.max = 0, 0.0, None

    def add(self, v):
        if v is None:
            return
        self.n += 1
        self.sum += v
        self.max = v if self.max is None else max(self.max, v)

    def out(self, nd=1):
        return {"avg": round(self.sum / self.n, nd) if self.n else None,
                "max": round(self.max, nd) if self.max is not None else None}


class SessionRecorder:
    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.active = False

    def start(self, game, info=None):
        self.active = True
        self.game = game
        self.info = dict(info or {})
        self.t0 = time.time()
        self.mono0 = time.monotonic()
        self.last_mono = self.mono0
        self.stats = {k: _Stat() for k in ("cpu", "gpu", "cpu_w", "gpu_w", "fan1", "fan2", "cpu_mhz", "gpu_mhz",
                                            "fps", "cpu_mhz_free")}
        self.secs = {"total": 0.0, "cpu_limit": 0.0, "gpu_hot": 0.0, "gpu_throttle": 0.0,
                     "battery": 0.0, "boost": 0.0, "perf": 0.0, "fans_max": 0.0}
        self.timeline = []
        self.events = []
        self._next_point = self.mono0
        self.event("start", f"{game} detected")
        log.info("session started: %s", game)

    def event(self, kind, text):
        if self.active:
            self.events.append({"t": round(time.monotonic() - self.mono0, 1), "kind": kind, "text": text})

    def add(self, cpu=None, gpu=None, cpu_w=None, gpu_w=None, fan1=None, fan2=None,
            boost=False, perf=False, battery=False, fans_max=False, gpu_thermal=None,
            cpu_mhz=None, gpu_mhz=None, fps=None, cpu_free=False):
        if not self.active:
            return
        now = time.monotonic()
        dt = min(5.0, now - self.last_mono)
        self.last_mono = now
        # Implausible readings (sensor glitches) must not reach the stats or the timeline.
        if cpu_w is not None and not 0 <= cpu_w <= MAX_PLAUSIBLE_W:
            cpu_w = None
        if gpu_w is not None and not 0 <= gpu_w <= MAX_PLAUSIBLE_W:
            gpu_w = None
        if gpu_mhz is not None and not 0 <= gpu_mhz <= MAX_PLAUSIBLE_MHZ:
            gpu_mhz = None
        for k, v in (("cpu", cpu), ("gpu", gpu), ("cpu_w", cpu_w), ("gpu_w", gpu_w),
                     ("fan1", fan1), ("fan2", fan2), ("cpu_mhz", cpu_mhz), ("gpu_mhz", gpu_mhz), ("fps", fps)):
            self.stats[k].add(v)
        if cpu_free:                    # no cap, boost allowed, on AC: what this CPU does unrestricted
            self.stats["cpu_mhz_free"].add(cpu_mhz)
        s = self.secs
        s["total"] += dt
        s["cpu_limit"] += dt if (cpu or 0) >= CPU_LIMIT_C else 0
        s["gpu_hot"] += dt if (gpu or 0) >= GPU_HOT_C else 0
        s["gpu_throttle"] += dt if gpu_thermal else 0
        s["battery"] += dt if battery else 0
        s["boost"] += dt if boost else 0
        s["perf"] += dt if perf else 0
        s["fans_max"] += dt if fans_max else 0
        if now >= self._next_point:
            self._next_point = now + TIMELINE_EVERY_S
            self.timeline.append([round(now - self.mono0, 1), cpu, gpu, fan1, fan2,
                                  None if cpu_w is None else round(cpu_w, 1),
                                  None if gpu_w is None else round(gpu_w, 1),
                                  None if cpu_mhz is None else round(cpu_mhz),
                                  None if gpu_mhz is None else round(gpu_mhz),
                                  None if fps is None else round(fps)])

    def finish(self):
        """Returns the saved file path, or None if the session was too short."""
        if not self.active:
            return None
        self.active = False
        dur = time.monotonic() - self.mono0
        if dur < MIN_SESSION_S:
            log.info("session %s too short (%.0f s), not saved", self.game, dur)
            return None
        self.event("end", f"{self.game} closed")
        tot = max(1.0, self.secs["total"])
        pct = {k: round(100 * v / tot) for k, v in self.secs.items() if k != "total"}
        summary = {
            "game": self.game,
            "start": datetime.datetime.fromtimestamp(self.t0).isoformat(timespec="seconds"),
            "duration_s": round(dur),
            "cpu": self.stats["cpu"].out(), "gpu": self.stats["gpu"].out(),
            "cpu_w": self.stats["cpu_w"].out(), "gpu_w": self.stats["gpu_w"].out(),
            "fan1": self.stats["fan1"].out(0), "fan2": self.stats["fan2"].out(0),
            "cpu_mhz": self.stats["cpu_mhz"].out(0),
            "cpu_mhz_free": self.stats["cpu_mhz_free"].out(0), "gpu_mhz": self.stats["gpu_mhz"].out(0),
            "fps": self.stats["fps"].out(0), "fps_low": _low([r[-1] for r in self.timeline]),
            "pct": pct,
            "alerts": sum(1 for e in self.events if e["kind"] == "alert"),
            "dropouts": sum(1 for e in self.events if e["kind"] == "dropout"),
            "info": self.info,
        }
        data = {"summary": summary, "events": self.events,
                "timeline_cols": ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w", "cpu_mhz", "gpu_mhz", "fps"],
                "timeline": self.timeline}
        safe = re.sub(r"[^\w.-]+", "_", self.game)[:40]
        path = os.path.join(self.folder, f"{datetime.datetime.fromtimestamp(self.t0):%Y%m%d-%H%M%S}_{safe}.json")
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"))
            os.replace(tmp, path)
            log.info("session saved: %s (%d s)", path, dur)
        except OSError:
            log.exception("session save failed")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        return path


def _low(values, pct=5):
    """The FPS you get in the worst moments: the 5th percentile of the readings (None without data)."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    return v[min(len(v) - 1, int(len(v) * pct / 100))]


# A session report pops up only when one of these happened. Same limits as the report's health checks.
ATTENTION = (
    ("cpu_limit", 10, "the CPU sat at its 100 °C limit {v}% of the time"),
    ("gpu_hot", 10, "the GPU ran at 87 °C or more {v}% of the time"),
    ("gpu_throttle", 5, "the GPU was slowed by heat or power {v}% of the time"),
)


def needs_attention(sm):
    """Reasons this session deserves a look (empty list: nothing bad happened)."""
    pct = sm.get("pct") or {}
    out = [msg.format(v=pct.get(key, 0)) for key, limit, msg in ATTENTION if pct.get(key, 0) >= limit]
    if sm.get("dropouts"):
        out.append(f"fan control dropped out {sm['dropouts']} time(s)")
    if sm.get("alerts"):
        out.append(f"{sm['alerts']} alert(s) were raised")
    return out


def clock_summary(sm):
    """One line about FPS, clocks and power for the report, or "" for sessions recorded before these were kept."""
    parts = []
    f = (sm.get("fps") or {})
    if f.get("avg") is not None:
        low = sm.get("fps_low")
        parts.append(f"FPS avg {f['avg']:.0f}" + (f" (low {low:.0f})" if low is not None else ""))
    c = (sm.get("cpu_mhz") or {})
    if c.get("avg") is not None:
        parts.append(f"CPU clock avg {c['avg'] / 1000:.1f} GHz (max {c['max'] / 1000:.1f})")
    g = (sm.get("gpu_mhz") or {})
    if g.get("avg") is not None:
        parts.append(f"GPU clock avg {g['avg']:.0f} MHz (max {g['max']:.0f})")
    w = (sm.get("gpu_w") or {})
    if w.get("avg") is not None:
        parts.append(f"GPU power avg {w['avg']:.0f} W (max {w['max']:.0f})")
    return "   ·   ".join(parts)


_STAT_KEYS = ("cpu", "gpu", "cpu_w", "gpu_w", "fan1", "fan2", "cpu_mhz", "gpu_mhz", "fps", "cpu_mhz_free")


def normalize_summary(sm):
    """Fill the keys the History tab and report read with safe defaults (None / 0), so an old, hand-edited
    or damaged file cannot crash them. Raises ValueError if `sm` is not a summary dict at all."""
    if not isinstance(sm, dict):
        raise ValueError("summary is not an object")
    sm = dict(sm)
    for k in _STAT_KEYS:
        v = sm.get(k)
        v = dict(v) if isinstance(v, dict) else {}
        v.setdefault("avg", None)
        v.setdefault("max", None)
        sm[k] = v
    if not isinstance(sm.get("pct"), dict):
        sm["pct"] = {}
    if not isinstance(sm.get("info"), dict):
        sm["info"] = {}
    if not isinstance(sm.get("game"), str) or not sm["game"]:
        sm["game"] = "?"
    if not isinstance(sm.get("start"), str):
        sm["start"] = ""
    for k in ("duration_s", "alerts", "dropouts"):
        v = sm.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            sm[k] = 0
    return sm


def list_sessions(folder, limit=100):
    """Newest first: [(path, summary), ...]"""
    out = []
    try:
        names = sorted((n for n in os.listdir(folder) if n.endswith(".json")), reverse=True)[:limit]
    except OSError:
        return out
    for n in names:
        p = os.path.join(folder, n)
        try:
            with open(p, encoding="utf-8") as f:
                out.append((p, normalize_summary(json.load(f)["summary"])))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def load(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("not a session file")
    data["summary"] = normalize_summary(data.get("summary"))
    if not isinstance(data.get("events"), list):
        data["events"] = []
    if not isinstance(data.get("timeline"), list):
        data["timeline"] = []
    return data


def _csv_safe(v):
    """Stop spreadsheets running a text cell as a formula (CSV injection); numbers pass through."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


# ---- History: trends, comparison, export ------------------------------------------------------
def by_game(items):
    """{game: [summary, ...] oldest first} from list_sessions() output; each summary gets its '_path'.
    Sessions are grouped by the game's process (a profile's sessions are named after the profile, older
    ones after the exe, e.g. "My Game" and "mygame.exe"); the newest session's name labels the group."""
    groups = {}
    for path, sm in items:
        key = ((sm.get("info") or {}).get("profile") or sm.get("game") or "?").lower()
        groups.setdefault(key, []).append(dict(sm, _path=path))
    out = {}
    for sms in groups.values():
        sms.sort(key=lambda x: x.get("start", ""))
        out[sms[-1].get("game") or "?"] = sms
    return out


def stat(sm, key, which="avg"):
    v = sm.get(key)
    return v.get(which) if isinstance(v, dict) else v


def trend_text(sms):
    """'CPU peak 91 → 85 °C · GPU peak 52 → 76 °C · FPS 88 → 92', first session to latest, for what was recorded."""
    if len(sms) < 2:
        return "Only one session so far: play again to see a trend."
    first, last = sms[0], sms[-1]
    parts = []
    for label, key, which, unit in (("CPU peak", "cpu", "max", " °C"), ("GPU peak", "gpu", "max", " °C"),
                                    ("FPS", "fps", "avg", "")):
        a, b = stat(first, key, which), stat(last, key, which)
        if a is not None and b is not None:
            parts.append(f"{label} {a:.0f} → {b:.0f}{unit}")
    return "   ·   ".join(parts) or "Not enough data recorded yet."


# (label, key, which, unit, digits, lower is better?)
COMPARE_ROWS = (
    ("Duration", "duration_s", None, " min", 0, None),
    ("FPS average", "fps", "avg", "", 0, False),
    ("FPS low", "fps_low", None, "", 0, False),
    ("CPU peak", "cpu", "max", " °C", 0, True),
    ("CPU average", "cpu", "avg", " °C", 0, True),
    ("GPU peak", "gpu", "max", " °C", 0, True),
    ("GPU average", "gpu", "avg", " °C", 0, True),
    ("CPU clock avg", "cpu_mhz", "avg", " GHz", 2, None),
    ("GPU clock avg", "gpu_mhz", "avg", " GHz", 2, None),
    ("CPU power avg", "cpu_w", "avg", " W", 0, None),
    ("GPU power avg", "gpu_w", "avg", " W", 0, None),
    ("Fan average", "fan1", "avg", " RPM", 0, True),
    ("CPU at its limit", ("pct", "cpu_limit"), None, " %", 0, True),
    ("GPU hot", ("pct", "gpu_hot"), None, " %", 0, True),
    ("Fan dropouts", "dropouts", None, "", 0, True),
    ("Alerts", "alerts", None, "", 0, True),
)


def _value(sm, key, which):
    if isinstance(key, tuple):
        return (sm.get(key[0]) or {}).get(key[1])
    v = stat(sm, key, which) if which else sm.get(key)
    if key == "duration_s" and v is not None:
        v = v / 60
    if key in ("cpu_mhz", "gpu_mhz") and v is not None:
        v = v / 1000
    return v


def compare(a, b):
    """Rows of (label, text for a, text for b, verdict for b vs a: 'better' / 'worse' / 'same' / None)."""
    out = []
    for label, key, which, unit, nd, lower_better in COMPARE_ROWS:
        va, vb = _value(a, key, which), _value(b, key, which)
        if va is None and vb is None:
            continue
        fmt = lambda v: "—" if v is None else f"{v:.{nd}f}{unit}"
        verdict = None
        if lower_better is not None and va is not None and vb is not None:
            if round(va, nd) == round(vb, nd):
                verdict = "same"
            else:
                verdict = "better" if (vb < va) == lower_better else "worse"
        out.append((label, fmt(va), fmt(vb), verdict))
    return out


def export_csv(path, out_dir):
    """Write a session's timeline as CSV (columns by name, so old and new sessions both work). Returns its path."""
    data = load(path)
    cols = data.get("timeline_cols") or ["t", "cpu", "gpu", "fan1", "fan2", "cpu_w", "gpu_w"]
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, os.path.splitext(os.path.basename(path))[0] + ".csv")
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([_csv_safe(c) for c in cols])
        for row in data.get("timeline") or []:
            w.writerow(["" if v is None else _csv_safe(v) for v in list(row)[:len(cols)]])
    log.info("session exported: %s", out)
    return out
