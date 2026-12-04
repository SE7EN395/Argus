"""OMEN key listener.

The OMEN key on HP gaming laptops is not a normal keyboard key: the firmware reports it as an
HP WMI event (class hpqBEvnt in root\\wmi, EventID 29 = 0x1D) and nothing reaches the keyboard
hook. OMEN Gaming Hub used to react to it; this listener lets the app do so instead.
"""
import logging
import threading
import time

import pythoncom
import win32com.client

log = logging.getLogger("argus")

OMEN_KEY_EVENT_ID = 29
RETRY_S = 30
NEXT_EVENT_TIMEOUT_MS = 5000      # idle wake-ups: one (expected) timeout per 5 s instead of per 1 s
WBEM_S_TIMEDOUT = -2147209215     # 0x80043001, what SWbemEventSource.NextEvent reports on timeout


def backoff_s(n):
    """Wait after the n-th consecutive immediate failure: 0.2, 0.4, 0.8 ... capped at 5 s."""
    return min(5.0, 0.1 * (2 ** n))


def is_wbem_timeout(exc):
    """True when `exc` is NextEvent's normal 'no event within the timeout' error (not a failure)."""
    try:
        if getattr(exc, "hresult", None) == WBEM_S_TIMEDOUT:
            return True
        info = getattr(exc, "excepinfo", None)
        return bool(info) and len(info) > 5 and info[5] == WBEM_S_TIMEDOUT
    except Exception:
        return False


class OmenKeyListener(threading.Thread):
    """Calls `callback()` (on this thread) each time the OMEN key is pressed."""

    def __init__(self, callback, debounce_s=0.6):
        super().__init__(name="omen-key", daemon=True)
        self._callback = callback
        self._debounce = debounce_s
        self._stop_evt = threading.Event()
        self._last = 0.0

    def stop(self):
        self._stop_evt.set()

    def run(self):
        pythoncom.CoInitialize()
        while not self._stop_evt.is_set():
            try:
                svc = win32com.client.Dispatch("WbemScripting.SWbemLocator").ConnectServer(".", "root\\wmi")
                query = svc.ExecNotificationQuery("SELECT * FROM hpqBEvnt")
            except Exception as e:
                log.warning("OMEN key listener unavailable (retrying in %d s): %s", RETRY_S, e)
                self._stop_evt.wait(RETRY_S)
                continue
            log.info("OMEN key listener started")
            last_loop = time.monotonic()
            fast_fails = 0
            while not self._stop_evt.is_set():
                if time.monotonic() - last_loop > 20:   # the loop only stalls when the PC slept:
                    log.info("OMEN key listener: re-subscribing after sleep")   # the subscription may be dead
                    break
                last_loop = time.monotonic()
                t0 = time.monotonic()
                try:
                    ev = query.NextEvent(NEXT_EVENT_TIMEOUT_MS)     # raises on timeout: just loop
                    fast_fails = 0
                except Exception as e:
                    # A real timeout is normal idle flow, never a failure for the backoff logic. Unknown
                    # errors that took a while to arrive are treated the same (as before).
                    if is_wbem_timeout(e) or time.monotonic() - t0 >= 0.5:
                        fast_fails = 0
                        continue
                    # Failed immediately (dead subscription?): never spin; back off, then re-subscribe.
                    fast_fails += 1
                    if fast_fails >= 5:
                        log.warning("OMEN key listener: NextEvent keeps failing, re-subscribing")
                        break
                    self._stop_evt.wait(backoff_s(fast_fails))
                    continue
                try:
                    if int(ev.EventID) != OMEN_KEY_EVENT_ID:
                        continue
                except Exception:
                    continue
                now = time.monotonic()
                if now - self._last < self._debounce:
                    continue
                self._last = now
                try:
                    self._callback()
                except Exception:
                    log.exception("OMEN key handler failed")
