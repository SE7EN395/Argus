"""Lets the NVIDIA GPU sleep on the desktop by stopping 'NVIDIA Display Container LS'
(it wakes the dGPU every few seconds), and starts it again for games (it hosts NVIDIA's
power manager / Dynamic Boost) or when the user wants the NVIDIA Control Panel.

The service's startup type is left untouched (Automatic), so without this app everything
behaves exactly as NVIDIA shipped it. When the app exits, the service is started again.
"""
import logging
import os
import re
import threading
import time

import psutil
import win32service
import win32serviceutil

from argus import system_tools

log = logging.getLogger("argus")

SERVICE = "NVDisplay.ContainerLocalSystem"
CONTROL_PANEL = r"shell:AppsFolder\NVIDIACorp.NVIDIAControlPanel_56jybvy8sckqj!NVIDIACorp.NVIDIAControlPanel"
RESTOP_INTERVAL_S = 60          # don't fight anything that restarts it more often than this
UNSTOPPABLE_BACKOFF_S = 600     # Windows said "control not valid" (1052): the service cannot be stopped now
INSTALLER = re.compile(r"(?i)^(setup|nvi2|.*nvidia.*(install|setup|update).*)\.exe$")


def _default_state_dir():
    """The Argus folder in %APPDATA% (the controller's data dir), or None where it can't be worked out / in tests."""
    if os.environ.get("ARGUS_DRY_RUN") == "1":
        return None
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "Argus")


def _status():
    try:
        return win32serviceutil.QueryServiceStatus(SERVICE)[1]
    except Exception:
        return None


def _nvidia_installer_running():
    for p in psutil.process_iter(["name", "exe"]):
        name, exe = p.info.get("name") or "", (p.info.get("exe") or "").lower()
        if INSTALLER.match(name) and ("nvidia" in exe or "nvidia" in name.lower()):
            return True
    return False


class NvidiaServiceManager(threading.Thread):
    MARKER_NAME = "nvidia_service_stopped.flag"

    def __init__(self, enabled=True, state_dir=None):
        super().__init__(name="nvidia-service", daemon=True)
        self.enabled = enabled
        d = state_dir if state_dir is not None else _default_state_dir()
        self._marker = os.path.join(d, self.MARKER_NAME) if d else None
        self._need = False               # a game needs it
        self._hold_until = 0.0           # user asked for it (Control Panel)
        self._we_stopped = False
        self._last_stop = 0.0
        self._last_start = 0.0
        self._no_stop_until = 0.0        # after a 1052, don't try to stop it again until then
        self._kick = threading.Event()
        self._quit = threading.Event()
        self.state = "unknown"

    # ---- API (any thread) ---------------------------------------------------
    def set_needed(self, needed):
        if needed != self._need:
            self._need = needed
            self._kick.set()

    def hold(self, minutes=30):
        self._hold_until = time.monotonic() + minutes * 60
        self._kick.set()

    def set_enabled(self, on):
        self.enabled = on
        self._kick.set()

    def open_control_panel(self):
        """Start the service (held for 30 min), wait until it's up, then open the Control Panel."""
        self.hold(30)

        def go():
            for _ in range(40):
                if _status() == win32service.SERVICE_RUNNING:
                    break
                time.sleep(0.25)
            try:
                system_tools.open_in_shell(CONTROL_PANEL)
            except OSError:
                log.exception("could not open the NVIDIA Control Panel")
        threading.Thread(target=go, daemon=True).start()

    def stop_manager(self):
        self._quit.set()
        self._kick.set()
        self.join(15)

    # ---- crash recovery marker: present while we have the service stopped ------------
    def _write_marker(self):
        if not self._marker:
            return
        try:
            os.makedirs(os.path.dirname(self._marker), exist_ok=True)
            with open(self._marker, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except OSError:
            log.warning("could not write the NVIDIA service marker", exc_info=True)

    def _clear_marker(self):
        if self._marker:
            try:
                os.remove(self._marker)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("could not remove the NVIDIA service marker", exc_info=True)

    def _recover(self):
        """A previous run was killed while the service was stopped: start it again."""
        if self._marker and os.path.exists(self._marker):
            if _status() == win32service.SERVICE_STOPPED:
                log.info("NVIDIA service was left stopped by a previous run; starting it")
                self._start("crash recovery")
            self._clear_marker()

    # ---- worker ---------------------------------------------------------------
    def run(self):
        try:
            self._recover()
        except Exception:
            log.exception("nvidia service recovery failed")
        while not self._quit.is_set():
            try:
                self._step()
            except Exception:
                log.exception("nvidia service step failed")
            self._kick.wait(2.0)
            self._kick.clear()
        # App exiting: leave NVIDIA exactly as it normally runs (it may have been stopped by a
        # previous run of this app, so don't rely on _we_stopped).
        if _status() == win32service.SERVICE_STOPPED:
            self._start("app exit")
        if _status() != win32service.SERVICE_STOPPED:
            self._clear_marker()

    def _step(self):
        st = _status()
        if st is None:
            self.state = "not installed"
            return
        want_running = (not self.enabled or self._need or time.monotonic() < self._hold_until)
        if want_running:
            if st == win32service.SERVICE_STOPPED and (self._we_stopped or self._need or
                                                       time.monotonic() < self._hold_until):
                self._start("game" if self._need else ("user" if self.enabled else "feature off"))
            self.state = "running"
            return
        if st == win32service.SERVICE_RUNNING:
            started_by_us = self._last_start > self._last_stop
            if not started_by_us and time.monotonic() - self._last_stop < RESTOP_INTERVAL_S:
                # Something else restarted it right after we stopped it: back off.
                self.state = "running"
                return
            if _nvidia_installer_running():
                self.state = "running (NVIDIA installer active)"
                return
            if time.monotonic() < self._no_stop_until:
                self.state = "running (Windows will not let it stop right now)"
                return
            if not self._stop():
                self.state = "running (Windows will not let it stop right now)"
                return
        self.state = "stopped (GPU can sleep)"

    def _start(self, why):
        self._last_start = time.monotonic()
        ok = True
        try:
            win32serviceutil.StartService(SERVICE)
            log.info("NVIDIA Display Container started (%s)", why)
        except Exception as e:
            if getattr(e, "winerror", None) != 1056:     # already running
                ok = False
                log.exception("start NVIDIA service failed")
        self._we_stopped = False
        if ok:
            self._clear_marker()

    def _stop(self):
        """Returns True if the service was stopped (or already was), False if Windows refused."""
        self._last_stop = time.monotonic()
        try:
            win32serviceutil.StopService(SERVICE)
            self._we_stopped = True
            self._write_marker()
            log.info("NVIDIA Display Container stopped (desktop: let the GPU sleep)")
            return True
        except Exception as e:
            code = getattr(e, "winerror", None)
            if code == 1062:                             # not started: nothing to do
                return True
            if code == 1052:                             # service cannot accept this control right now
                self._no_stop_until = time.monotonic() + UNSTOPPABLE_BACKOFF_S
                log.info("NVIDIA service cannot be stopped right now (error 1052); trying again in %d min",
                         UNSTOPPABLE_BACKOFF_S // 60)
                return False
            log.exception("stop NVIDIA service failed")
            return False
