"""Which laptop is this, and may Argus write to it?

The HP BIOS fan interface differs between models, so Argus only controls hardware it knows:

    verified      a Victus board on VERIFIED_BOARDS          everything on
    unverified    another Victus                             nothing is written until the user confirms,
                                                             then fans never go below the minimum and
                                                             HP Performance mode stays off
    unsupported   anything else                              monitor only
    unknown       the model could not be read                monitor only

The model is read from the registry copy of the SMBIOS tables: no WMI, nothing that can hang at logon.
"""
import logging
import os

from argus.hp_bios import LEVEL_BIOS_AUTO

log = logging.getLogger("argus")

VERIFIED_BOARDS = frozenset({"8E5F"})          # Victus 15-fb3xxx
VERIFIED, UNVERIFIED, UNSUPPORTED, UNKNOWN = "verified", "unverified", "unsupported", "unknown"

_BIOS_KEY = r"HARDWARE\DESCRIPTION\System\BIOS"
_CPU_KEY = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"


def _read_registry():
    import winreg
    out = {}
    for key, names in ((_BIOS_KEY, ("SystemManufacturer", "SystemProductName", "BaseBoardProduct")),
                       (_CPU_KEY, ("VendorIdentifier",))):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
            for n in names:
                out[n] = str(winreg.QueryValueEx(k, n)[0]).strip()
    return out


class Support:
    def __init__(self, status, product="", board="", cpu_vendor="", confirmed=False):
        self.status, self.product, self.board, self.cpu_vendor = status, product, board, cpu_vendor
        self.confirmed = bool(confirmed)       # the user accepted an unverified Victus

    def can_control(self):
        return self.status == VERIFIED or (self.status == UNVERIFIED and self.confirmed)

    def message(self):
        """What the window says, or None when there is nothing to say."""
        if self.status == UNVERIFIED and not self.confirmed:
            return (f"{self.product} (board {self.board}) has not been tested with Argus. It is only "
                    "monitoring until you allow it to control this laptop.")
        if self.status == UNSUPPORTED:
            return f"Argus supports HP Victus laptops only. On {self.product or 'this PC'} it only monitors."
        if self.status == UNKNOWN:
            return "Argus could not read this laptop's model, so it only monitors."
        return None


def classify(info, confirmed_board=""):
    maker = info.get("SystemManufacturer", "")
    product = info.get("SystemProductName", "")
    board = info.get("BaseBoardProduct", "").upper()
    cpu = info.get("VendorIdentifier", "")
    if not product or not board:
        return Support(UNKNOWN, product, board, cpu)
    is_victus = maker.upper() in ("HP", "HEWLETT-PACKARD") and "victus" in product.lower()
    if not is_victus:
        return Support(UNSUPPORTED, product, board, cpu)
    if board in VERIFIED_BOARDS:
        return Support(VERIFIED, product, board, cpu)
    return Support(UNVERIFIED, product, board, cpu, confirmed=confirmed_board.upper() == board)


def detect(confirmed_board="", read=None):
    if read is None:
        if os.environ.get("ARGUS_DRY_RUN") == "1":
            return Support(VERIFIED, "dry run", "8E5F")
        read = _read_registry
    try:
        s = classify(read(), confirmed_board or "")
    except Exception:
        log.exception("laptop model could not be read")
        s = Support(UNKNOWN)
    log.info("laptop: %s (board %s, %s): %s", s.product or "?", s.board or "?", s.cpu_vendor or "?", s.status)
    return s


class GuardedBios:
    """Wraps HpBios so that no write can reach an unsupported laptop, whatever calls it."""

    def __init__(self, bios, support, min_level):
        self._bios, self._support, self._min = bios, support, min_level

    def __getattr__(self, name):                # reads pass straight through
        return getattr(self._bios, name)

    def _limited(self):
        return self._support.status != VERIFIED

    def set_fan_levels(self, fan1, fan2):
        if not self._support.can_control():
            return
        if self._limited():
            fan1, fan2 = (v if v == LEVEL_BIOS_AUTO else max(self._min, v) for v in (fan1, fan2))
        self._bios.set_fan_levels(fan1, fan2)

    def release_to_bios(self):
        if self._support.can_control():
            self._bios.release_to_bios()

    def set_hp_mode(self, performance):
        if self._support.can_control():
            self._bios.set_hp_mode(performance and not self._limited())

    def set_max_fan(self, on):
        if self._support.can_control():
            self._bios.set_max_fan(on)

    def call(self, command_type, payload=()):
        raise PermissionError("raw BIOS calls are not available through the guard")
