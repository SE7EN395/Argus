"""One-click fan curve presets (RPM at each of the five curve temperatures)."""

# RPM at 45 / 55 / 65 / 75 / 85 C. All end at full speed at 85 C; the app's safety latch
# (full speed near the CPU's limit) applies on top of every preset.
PRESETS = {
    "Quiet": [1800, 2400, 3200, 4200, 5500],
    "Balanced": [2000, 2800, 3600, 4500, 5500],      # the app's default curve
    "Performance": [2800, 3400, 4200, 5000, 5500],
}


def points(name, temps):
    """The preset as the [[temp, rpm], ...] list the app stores."""
    return [[t, r] for t, r in zip(temps, PRESETS[name])]


def current(curve, curve_gpu, linked):
    """Name of the preset the curve(s) match exactly, or None for a custom curve.
    With linked fans only the main curve matters; otherwise both must match."""
    def rpms(c):
        return [int(p[1]) for p in c]
    for name, r in PRESETS.items():
        if rpms(curve) == r and (linked or rpms(curve_gpu) == r):
            return name
    return None
