"""Facts about this laptop's CPU, and the clock limits Argus starts from on it."""
import winreg

FLOOR_SHARE = 0.68            # default lowest cap Argus uses on its own: this share of the base clock
BELOW_BASE_SHARE = 0.95       # a first cap that bites even with turbo off
FALLBACK_FLOOR_MHZ, FALLBACK_BELOW_BASE_MHZ = 2600, 3600      # when the base clock can't be read


def base_mhz():
    """The CPU's base clock as Windows reports it, to the nearest 100 MHz. 0 when it can't be read."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            mhz = int(winreg.QueryValueEx(k, "~MHz")[0])
    except (OSError, ValueError):
        return 0
    return (mhz + 50) // 100 * 100 if 800 <= mhz <= 7000 else 0


def name():
    """The processor's name as Windows reports it, or "" when it can't be read."""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        return ""


def default_floor_mhz(base=None):
    """The lowest cap offered by default (the user can change it). `base` None = ask this CPU."""
    base = base_mhz() if base is None else base
    if not base:
        return FALLBACK_FLOOR_MHZ
    return max(1500, min(3000, int(base * FLOOR_SHARE / 100 + 0.5) * 100))


def below_base_mhz(base):
    """A clock just under the base clock: what the heat guard caps to first."""
    return max(1500, int(base * BELOW_BASE_SHARE) // 100 * 100) if base else FALLBACK_BELOW_BASE_MHZ
