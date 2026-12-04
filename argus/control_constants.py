"""Timings, limits and names shared by the controller's parts."""
import re

CALM_TICK_S = 1.0           # idle, window hidden, cool and steady, on AC
CALM_TICK_BATT_S = 2.0      # the same on battery
CALM_DT_S = 0.9             # a measured tick period at least this long counts as a calm (slow) tick
MIN_TICK_GAP_S = 0.1        # a late tick still leaves this much idle time before the next
CALM_N = 8                  # this many consecutive steady ticks first
CALM_MAX_C = 62.0           # only below this smoothed CPU temperature
CALM_TEMP_BAND_C = 1.5      # steady = within this band
CALM_PPT_BAND_W = 6.0       # ...and within this package power band
TICK_S = 0.5                # control + UI update rate (sensors sample on their own thread)
SLOW_EVERY_N_TICKS = 3      # game scan + power source every ~1.5 s
FANS_EVERY_N_TICKS = 2      # read actual fan RPM every ~1 s
TELEMETRY_EVERY_N_TICKS = 60  # log while gaming every ~30 s
GAME_END_GRACE_S = 20       # keep boost this long after the game closes (loading screens, restarts)
MAXFAN_EVERY_N_READS = 5     # the max-fan flag changes rarely: read it every ~5 s, not every second
RESUME_GAP_S = 8            # a loop stall this long (tick is 0.5 s) is logged: sleep, or starved of CPU?
RESUME_FALLBACK_S = 45      # ...and counts as a sleep on its own only this long without a Windows wake event
RESUME_DEDUPE_S = 5         # a wake event and the gap check describe the same resume: handle it once
RESUME_QUIET_S = 25         # after a resume the fan-dropout watchdog stays silent this long (the EC has dropped manual control)
RESUME_ALERT_QUIET_S = 45   # a dropout this soon after a resume is repaired as always, but raises no user alert
COOLER_RETRY_S = 60         # Cooler idle that is not in force is asked for again this often
COOLER_CHECK_S = 60         # while Cooler idle holds the value, check this often that the power plan is still the one it changed
STAGE_LOG_S = 600           # slowest control-loop steps are summarised in the log this often
WHY_HOT_EVERY_S = 300       # "why is it hot" process sampling after a heat-guard cap: at most this often
WHY_HOT_MIN_SHARE = 3.0     # a process must use at least this % of the CPU to be named
WHY_HOT_TOP_N = 3
REWRITE_S = 20             # re-assert levels in case something else overrides them
KEEPALIVE_S = 60            # renew manual fan control (EC times out after ~130 s)
CONTROL_TAU_S = 2.5         # fans follow a smoothed temperature (raw CPU temp spikes in <1 s)
HYSTERESIS_C = 3            # auto: only slow down after temps drop this much
STEP_DOWN = 1               # auto: max levels (x100 RPM) to drop per tick (~2 per second)
SENSOR_STALE_S = 4          # hand back to BIOS if CPU temp unreadable this long
# Safety: full fan speed when the smoothed temperature reaches these (per sensor type).
# The AMD sensor reads the hot die directly (Ryzen boosts up to its 100 C limit by design).
CRITICAL = {"AMD": (95, 85), "ACPI": (90, 82)}   # (on at, off at)
CRITICAL_C = 90             # shown in the UI text
# Load anticipation: CPU package power (PPT) jumps a second or two before the temperature does.
# The fans are given a head start of LEAD_C_PER_W degrees per watt of sudden power rise
# (fast average above slow average), capped at the user's "ppt_lead_c" setting.
LEAD_C_PER_W = 0.15
LEAD_FAST_S, LEAD_SLOW_S = 1.0, 12.0
FAN_WRITE_FAILS_RELEASE = 3     # this many failed fan-speed writes in a row hand the fans to the BIOS
RESTART_MAX, RESTART_WINDOW_S, RESTART_PAUSE_S = 3, 600, 1.0   # a crashed control loop is restarted this often
WATCHDOG_STALL_S = 20       # the independent watchdog frees the fans if the control loop is silent this long
WATCHDOG_POLL_S = 2.0
WATCHDOG_FROZEN_S = 3 * WATCHDOG_POLL_S   # the watchdog itself overslept this much: the whole process was stopped
UI_STALL_S = 3.0             # the window's pump is this late beyond its own interval: record where it is
UI_STALL_LOG_S = 60          # ...at most this often
FREEZE_DUMP_S = 30           # the watchdog itself silent this long: a C timer writes every thread's stack
FREEZE_REARM_S = 10
BOOST_OVER_BASE = 1.05       # clock this far above base while Cooler idle holds: boost got through
BOOST_SAMPLES = 2
BOOST_LOG_S = 600
RETRY_S = 5                 # failed undo steps (Performance mode, CPU cap, Max processor state) are retried this often
SUBPROC_TIMEOUT_S = 12      # powercfg / tasklist / taskkill must never hang the control loop
DRR_SETTLE_S = 1.0          # wait before concluding that dynamic refresh was refused
AFTERBURNER_EXE = r"C:\Program Files (x86)\MSI Afterburner\MSIAfterburner.exe"
NO_WINDOW = 0x08000000
_GUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_HEX_RE = re.compile(r"^\s*0x[0-9a-fA-F]+\s*$")
MODE_BIOS, MODE_AUTO, MODE_MANUAL, MODE_TARGET = "bios", "auto", "manual", "target"
GAME_FAN_MAX, GAME_FAN_AUTO = "max", "auto"
MIN_FAN_LEVEL = 10      # x100 RPM: Argus never turns a fan off by itself (level 0 = fan OFF in the BIOS)
FLUSH_S = 15                # shutdown waits at most this long for the power-plan worker to restore
