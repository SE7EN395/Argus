"""Suggests profile changes from a game's recorded sessions. Suggestions only: nothing is applied unless
the user accepts it, one at a time.

The rules are deliberately simple so every suggestion can say exactly why. They look at the worst of the
recent sessions (peaks, time at a limit), because a profile must be safe for the heaviest scene, not the
average one.
"""
from argus import cpu_info
from argus.hp_bios import LEVEL_MAX

MIN_SESSIONS = 3
MIN_SESSION_S = 300           # shorter sessions (launchers, menus, quick checks) say little
RECENT = 5                    # only the latest sessions: an old driver or setting shouldn't decide
CAP_STEP_MHZ = 300
HOT_CAP_SHARE = 0.85          # first cap for a CPU at its limit: this share of the top clock it reached
LIGHT_CAP_SHARE = 0.77        # modest cap for a light CPU next to a hotter GPU
FAN_FULL_RPM = (LEVEL_MAX - 5) * 100    # average fan speed this high means the fans are flat out most of the time


def sessions_for(profile_key, profile_name, summaries):
    """This profile's sessions (recorded under the profile, or under the exe before it existed)."""
    key, name = (profile_key or "").lower(), (profile_name or "").lower()
    out = []
    for sm in summaries:
        rec_key = ((sm.get("info") or {}).get("profile") or "").lower()
        game = (sm.get("game") or "").lower()
        if rec_key == key or game == key or (name and game == name):
            out.append(sm)
    out.sort(key=lambda s: s.get("start", ""))
    return out


def _peak(sms, key):
    vals = [(s.get(key) or {}).get("max") for s in sms]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def _avg(sms, key):
    vals = [(s.get(key) or {}).get("avg") for s in sms]
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None


def _pct(sms, key):
    return max(((s.get("pct") or {}).get(key, 0) for s in sms), default=0)


def _cap_from(peak_mhz, share, floor):
    """A first CPU cap based on what this CPU actually reached, or None when no clock was recorded."""
    if not peak_mhz:
        return None
    cap = max(floor, int(peak_mhz * share) // 100 * 100)
    return cap if cap < peak_mhz else None


def suggest(profile, summaries, gpu_slot=0):
    """Returns (suggestions, notes, used).
    gpu_slot: the Afterburner slot chosen on the Game tab, 0 if no GPU curve is in use there.
    suggestions: [{"field", "value", "label", "reason"}] to offer with an Apply button; "also" holds further
    fields to set together with it.
    notes: [str] worth knowing but with nothing to change.  used: how many sessions were analysed."""
    sms = [s for s in summaries if (s.get("duration_s") or 0) >= MIN_SESSION_S][-RECENT:]
    if len(sms) < MIN_SESSIONS:
        return [], [f"Not enough to go on yet: {len(sms)} session{'s' if len(sms) != 1 else ''} of 5+ minutes "
                     f"recorded for this game, {MIN_SESSIONS} needed. Play a few more and ask again."], len(sms)

    out, notes = [], []
    cpu_peak, gpu_peak = _peak(sms, "cpu"), _peak(sms, "gpu")
    cpu_w = _avg(sms, "cpu_w")
    fan_avg = _avg(sms, "fan1")
    cpu_limit, gpu_hot, gpu_thr = _pct(sms, "cpu_limit"), _pct(sms, "gpu_hot"), _pct(sms, "gpu_throttle")
    cap = int(profile.get("cpu_cap_mhz") or 0)
    floor = int(profile.get("floor_mhz") or cpu_info.default_floor_mhz())
    clock_peak = _peak(sms, "cpu_mhz_free")      # only clocks reached with no cap, boost allowed, on AC
    no_clock = ("No CPU cap is suggested: Argus has no reading of how fast your CPU runs unrestricted. Play a "
                "session on AC power with no CPU cap and Full CPU boost on.")
    hottest = max(v for v in (cpu_peak, gpu_peak, 0) if v is not None)

    def add(field, value, label, reason):
        if profile.get(field) != value:
            out.append({"field": field, "value": value, "label": label, "reason": reason})

    # 1. The CPU hit its limit: rein it in.
    cpu_hot = cpu_limit >= 5 or (cpu_peak or 0) >= 95
    if cpu_hot:
        why = (f"In your last {len(sms)} sessions the CPU reached {cpu_peak:.0f} °C"
               + (f" and sat at its limit up to {cpu_limit}% of the time." if cpu_limit else "."))
        first = _cap_from(clock_peak, HOT_CAP_SHARE, floor)
        if cap == 0:
            if first:
                add("cpu_cap_mhz", first, f"Cap the CPU at {first} MHz",
                    why + f" Your CPU reached {clock_peak:.0f} MHz; a cap trims the hottest moments and "
                    "the governor can lower it further when needed.")
            elif not clock_peak:
                notes.append(why + " " + no_clock)
            else:
                notes.append(why + f" No lower CPU cap is suggested: the lowest cap allowed ({floor} MHz) is not "
                             f"below what the CPU reached ({clock_peak:.0f} MHz).")
        elif cap - CAP_STEP_MHZ >= floor:
            add("cpu_cap_mhz", cap - CAP_STEP_MHZ, f"Lower the CPU cap to {cap - CAP_STEP_MHZ} MHz",
                why + f" The current {cap} MHz cap isn't enough.")
        else:
            notes.append(why + f" The {cap} MHz cap is already close to the lowest allowed ({floor} MHz).")
        if not profile.get("governor", True):
            add("governor", True, "Turn Auto-protect on", why + " Auto-protect steps the cap down only while it's hot.")
        if profile.get("cpu_max_pct", 0) == 100:
            add("cpu_max_pct", 0, "Keep turbo boost off in this game",
                why + " Full CPU boost adds heat this game doesn't seem to need.")

    # 2. The CPU never worked hard and the GPU is the hotter part: give the GPU the cooling.
    elif (cpu_peak is not None and cpu_peak <= 75 and (cpu_w or 99) <= 25 and gpu_peak is not None
          and gpu_peak >= cpu_peak and cap == 0):          # only once: a capped session's clock is the cap
        modest = _cap_from(clock_peak, LIGHT_CAP_SHARE, floor)
        if not clock_peak:
            notes.append(no_clock)
        if modest:
            add("cpu_cap_mhz", modest, f"Cap the CPU at {modest} MHz",
                f"The CPU stayed light (about {cpu_w:.0f} W, peak {cpu_peak:.0f} °C) while the GPU was the hotter "
                f"part ({gpu_peak:.0f} °C). CPU and GPU share cooling, so a modest cap leaves more for the GPU.")

    # 3. GPU running hot or being slowed down.
    if gpu_hot >= 10 or gpu_thr >= 5:
        why = (f"The GPU reached {gpu_peak:.0f} °C" + (f", ran hot {gpu_hot}% of the time" if gpu_hot else "")
               + (f", and was slowed by heat or power {gpu_thr}% of the time" if gpu_thr else "") + ".")
        if gpu_slot > 1 and (not profile.get("ab") or profile.get("ab_profile") == 1):     # slot 1 is stock
            out.append({"field": "ab", "value": True, "also": {"ab_profile": gpu_slot},
                        "label": f"Apply GPU curve {gpu_slot}",
                        "reason": why + " An undervolt curve in Afterburner can run it cooler."})
        if profile.get("fan") != "max":
            add("fan", "max", "Run fans at max in this game", why + " Full fan speed is the quickest relief.")

    # 4. Fans: louder than they need to be, or unable to keep up.
    if profile.get("fan") == "max" and hottest and hottest <= 75 and not (gpu_hot or gpu_thr or cpu_limit):
        add("fan", "target", "Hold 75 °C instead of max fans",
            f"Even the hottest moment was only {hottest:.0f} °C. Holding 75 °C keeps it just as safe and much quieter.")
        add("target_c", 75, "Hold at 75 °C", "Pairs with the change above.")
    elif profile.get("fan") == "target" and fan_avg is not None and fan_avg >= FAN_FULL_RPM:
        target = int(profile.get("target_c") or 75)
        if hottest < 88 and target < 85:
            add("target_c", target + 2, f"Hold {target + 2} °C instead of {target} °C",
                f"To hold {target} °C the fans averaged {fan_avg:.0f} RPM, close to full speed. Two degrees "
                "warmer is still well within limits and noticeably quieter.")

    # Facts with no profile setting to change.
    drops = sum(s.get("dropouts") or 0 for s in sms)
    if drops:
        notes.append(f"Fan control dropped out {drops} time(s) across these sessions. Argus fixed each one; "
                     "no profile setting changes this. If it keeps happening, tell me.")
    if not out and not cpu_hot:
        notes.insert(0, f"This profile looks well tuned for what your last {len(sms)} sessions needed. "
                        "Nothing to change.")
    return out, notes, len(sms)
