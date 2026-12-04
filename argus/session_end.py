"""Runs cleanup when Windows is shutting down / restarting / signing the user out.

Windows tells every top-level window about the end of the session (WM_QUERYENDSESSION, then
WM_ENDSESSION) and then kills the process. Tk doesn't expose that message, so a tiny hidden
window on its own thread listens for it and calls `on_end` (hand the fans back to the BIOS,
remove the CPU cap, restart the NVIDIA service...).
"""
import logging
import threading

import win32api
import win32gui

log = logging.getLogger("argus")

WM_QUERYENDSESSION, WM_ENDSESSION = 0x0011, 0x0016
WM_POWERBROADCAST = 0x0218
PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x6, 0x7, 0x12
RESUME_EVENTS = (PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC)
CLASS_NAME = "ArgusSessionWatcher"


def start(on_end, on_resume=None):
    """Starts the listener thread. Returns it (daemon); `.ready` is set once the window exists and `.hwnd`
    holds it. `on_end` is called at most once; `on_resume` every time Windows reports a wake from sleep
    (the only reliable way to tell a real sleep from a program that was merely starved of CPU)."""
    done = threading.Event()
    ready = threading.Event()

    def wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_POWERBROADCAST:
            if wparam in RESUME_EVENTS and on_resume is not None:
                try:
                    on_resume()
                except Exception:
                    log.exception("resume handler failed")
            return 1
        if msg == WM_QUERYENDSESSION:
            return 1                                  # never veto a shutdown
        if msg == WM_ENDSESSION:
            if wparam and not done.is_set():          # wparam: the session really is ending
                done.set()
                log.info("Windows session ending: cleaning up")
                try:
                    on_end()
                except Exception:
                    log.exception("session-end cleanup failed")
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def run():
        try:
            wc = win32gui.WNDCLASS()
            wc.lpszClassName = CLASS_NAME
            wc.hInstance = win32api.GetModuleHandle(None)
            wc.lpfnWndProc = wndproc
            cls = win32gui.RegisterClass(wc)
            t.hwnd = win32gui.CreateWindow(cls, CLASS_NAME, 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
            ready.set()
            win32gui.PumpMessages()
        except Exception:
            log.exception("session watcher failed")
            ready.set()

    t = threading.Thread(target=run, name="session-watch", daemon=True)
    t.ready, t.hwnd = ready, None
    t.start()
    return t
