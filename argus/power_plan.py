"""The Windows power plan settings Argus changes."""
import logging
import os

from argus import system_tools
from argus.control_constants import _GUID_RE, _HEX_RE

log = logging.getLogger("argus")


class PowerPlan:
    """Reading and writing the Windows power plan (powercfg). Dry-run records instead."""

    # ---- CPU clock cap while gaming ----------------------------------------
    dry_calls = []      # ARGUS_DRY_RUN=1 (tests): record power-plan writes instead of making them
    dry_pct_calls = []  # same, for the Maximum processor state (%) writes
    dry_activations = 0
    dry_pct_value = 99  # what the dry-run "power plan" holds for Maximum processor state (AC)
    dry_scheme_calls = []       # the scheme each dry write was aimed at (None = the active one)
    dry_pct_scheme_calls = []
    dry_boost_calls = []        # same, for the processor boost mode writes
    dry_boost_value = None      # the dry-run AC boost mode; None = the plan has no readable boost setting

    @staticmethod
    def _dry():
        return os.environ.get("ARGUS_DRY_RUN") == "1"

    @classmethod
    def _active_scheme(cls):
        """GUID of the active power scheme, or None when it cannot be read (always None in dry-run)."""
        if cls._dry():
            return None
        r = system_tools.run_system_tool("powercfg.exe", ["/getactivescheme"])
        if r is None or r.returncode != 0:
            return None
        m = _GUID_RE.search(r.stdout or "")
        return m.group(0).lower() if m else None

    @classmethod
    def _scheme_exists(cls, scheme):
        """False only when powercfg lists the schemes and this GUID is not among them (the plan was
        deleted). Anything unclear counts as 'exists', so a restore is still attempted."""
        if not scheme or cls._dry():
            return True
        r = system_tools.run_system_tool("powercfg.exe", ["/list"])
        if r is None or r.returncode != 0 or not _GUID_RE.search(r.stdout or ""):
            return True
        return scheme.lower() in (r.stdout or "").lower()

    @classmethod
    def _plan_unreadable(cls, scheme):
        """No scheme GUID outside dry-run means powercfg could not be read: do not trust any saved value."""
        return scheme is None and not cls._dry()

    @staticmethod
    def _query_ac_dc(setting, scheme):
        """(ac, dc) of a SUB_PROCESSOR setting, or None. Locale independent: takes the two last
        '0x...' values after a ':' (the AC then DC index lines), whatever language the labels are in."""
        r = system_tools.run_system_tool("powercfg.exe", ["/qh", scheme or "SCHEME_CURRENT", "SUB_PROCESSOR", setting])
        if r is None or r.returncode != 0:
            return None
        vals = []
        for line in (r.stdout or "").splitlines():
            tail = line.rsplit(":", 1)[-1] if ":" in line else ""
            if _HEX_RE.match(tail):
                vals.append(int(tail.strip(), 16))
        return (vals[-2], vals[-1]) if len(vals) >= 2 else None

    @classmethod
    def _write_scheme(cls, scheme, writes):
        """Run the /set...valueindex commands for `scheme` (None = the active one); /setactive only
        when that scheme is the active one. True when every command succeeded."""
        if cls._dry():
            cls.dry_activations += 1
            return True
        target = scheme or "SCHEME_CURRENT"
        for kind, setting, v in writes:
            r = system_tools.run_system_tool("powercfg.exe", [kind, target, "SUB_PROCESSOR", setting, str(int(v))])
            if r is None or r.returncode != 0:
                log.error("powercfg %s failed (%s)", kind, None if r is None else r.returncode)
                return False
        if scheme is not None and scheme.lower() != (cls._active_scheme() or ""):
            return True                     # another scheme than the active one: nothing to re-apply
        r = system_tools.run_system_tool("powercfg.exe", ["/setactive", target])
        return r is not None and r.returncode == 0

    @classmethod
    def _procfreqmax(cls, scheme=None):
        """(ac, dc) CPU frequency cap of the scheme, or None when it cannot be read."""
        if cls._dry():
            return (0, 4000)
        return cls._query_ac_dc("PROCFREQMAX", scheme)

    @classmethod
    def _set_procfreqmax(cls, ac, dc, scheme=None):
        if cls._dry():
            cls.dry_calls.append((ac, dc))
            cls.dry_scheme_calls.append(scheme)
            return True
        return cls._write_scheme(scheme, (("/setacvalueindex", "PROCFREQMAX", ac),
                                                 ("/setdcvalueindex", "PROCFREQMAX", dc)))

    # ---- Maximum processor state (%) while gaming (AC only) --------------------
    @classmethod
    def _procthrottlemax_ac(cls, scheme=None):
        if cls._dry():
            return cls.dry_pct_value
        v = cls._query_ac_dc("PROCTHROTTLEMAX", scheme)
        return None if v is None else v[0]

    @classmethod
    def _set_procthrottlemax_ac(cls, pct, scheme=None):
        """Only the AC value is written, so battery behaviour is never touched. True on success."""
        if cls._dry():
            cls.dry_pct_calls.append(pct)
            cls.dry_pct_scheme_calls.append(scheme)
            cls.dry_pct_value = pct
            return True
        return cls._write_scheme(scheme, (("/setacvalueindex", "PROCTHROTTLEMAX", pct),))

    # ---- Processor boost mode (AC only), switched off with Cooler idle -----------
    @classmethod
    def _procboost_ac(cls, scheme=None):
        """AC "Processor performance boost mode" (0 = boost disabled), or None when it cannot be read."""
        if cls._dry():
            return cls.dry_boost_value
        v = cls._query_ac_dc("PERFBOOSTMODE", scheme)
        return None if v is None else v[0]

    @classmethod
    def _set_procboost_ac(cls, mode, scheme=None):
        """Only the AC value is written. True on success."""
        if cls._dry():
            cls.dry_boost_calls.append(mode)
            cls.dry_boost_value = mode
            return True
        return cls._write_scheme(scheme, (("/setacvalueindex", "PERFBOOSTMODE", mode),))
