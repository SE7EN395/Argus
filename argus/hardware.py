"""What this PC has. Optional parts are looked for here, once, and the rest of Argus asks this module.

    fans             HP Victus BIOS; any other PC gets NoFans (monitoring only)
    CPU temperature  AMD Ryzen Master on AMD processors, else the Windows (ACPI) sensor
    GPU readings     NVIDIA's NVML, else none
    GPU curves       MSI Afterburner, if installed
    FPS              PresentMon, if installed

Whether fans may be written to is decided by capabilities.Support, not here.
"""
import logging
import os
from dataclasses import dataclass

from argus import capabilities
from argus import fps
from argus.app_paths import system32
from argus.control_constants import AFTERBURNER_EXE

log = logging.getLogger("argus")


@dataclass
class Features:
    amd_cpu: bool = True
    nvidia: bool = True
    afterburner: bool = True
    presentmon: bool = True

    def summary(self, support=None):
        """[(part, what was found)] for the Settings tab."""
        fans = "HP Victus BIOS" if support is None or support.can_control() else "monitoring only"
        return [("Fan control", fans),
                ("CPU temperature", "AMD Ryzen Master when installed, else Windows" if self.amd_cpu
                 else "Windows sensor"),
                ("GPU readings", "NVIDIA" if self.nvidia else "not available (no NVIDIA driver)"),
                ("GPU curves", "MSI Afterburner" if self.afterburner else "not available (Afterburner not found)"),
                ("FPS", "PresentMon" if self.presentmon else "not available (PresentMon not found)")]


def _nvml_paths():
    return (os.path.join(system32(), "nvml.dll"),
            os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI",
                         "nvml.dll"))


def detect(support=None, exists=os.path.exists, presentmon=fps.find_presentmon):
    """Never raises. An unknown processor maker counts as AMD: its sensor is tried and falls back by itself."""
    return Features(amd_cpu=getattr(support, "cpu_vendor", "") != "GenuineIntel",
                    nvidia=any(exists(p) for p in _nvml_paths()),
                    afterburner=exists(AFTERBURNER_EXE),
                    presentmon=bool(presentmon()))


class NoFans:
    """Stands in for the fan interface on a PC that has none: reads nothing, writes nothing."""

    def fan_levels(self):
        return None, None

    def max_fan(self):
        return False

    def set_fan_levels(self, fan1, fan2):
        pass

    def release_to_bios(self):
        pass

    def set_hp_mode(self, performance):
        pass

    def set_max_fan(self, on):
        pass


def open_fans(support, factory):
    """The fan interface. On a PC that Argus would only monitor anyway, a missing HP interface is not an
    error; on a Victus it is."""
    try:
        return factory()
    except Exception as e:
        if support is not None and support.status in (capabilities.UNSUPPORTED, capabilities.UNKNOWN):
            log.info("no HP fan interface on this PC (%s): monitoring only", e)
            return NoFans()
        raise
