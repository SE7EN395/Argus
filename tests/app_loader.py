"""Loads the window module for tests, with its data in a temporary folder, and builds it on fake hardware."""
import importlib
import os
import sys

import scratch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["ARGUS_DRY_RUN"] = "1"

import argus                                        # noqa: E402

_module = None


def load():
    global _module
    if _module is not None:
        return _module
    for full in list(sys.modules):          # re-import these, so their data paths point at the temporary folder
        name = full.partition("argus.")[2]
        if name in ("app", "app_paths", "app_settings") or name.startswith("tab_"):
            del sys.modules[full]
            if hasattr(argus, name):
                delattr(argus, name)
    old_appdata = os.environ.get("APPDATA")
    temp = scratch.folder("argus-ui-")      # never the user's settings
    os.environ["APPDATA"] = temp
    try:
        mod = importlib.import_module("argus.app")
        paths = importlib.import_module("argus.app_paths")
        assert paths.DATA_DIR.startswith(temp) and mod.STATE_PATH.startswith(temp), "tests would use real data"
    finally:
        os.environ["APPDATA"] = old_appdata or ""
    _module = mod
    return mod


class FakeController:
    ui_visible = True
    ui_beat = None

    def __init__(self):
        self.sent = []

    def send(self, name, value=None):
        self.sent.append((name, value))

    def snapshot(self):
        return {}

    def wake(self):
        pass

    def stop(self, timeout=0):
        pass


def close_window(app):
    """Cancel pending timers first, so Tk does not complain about them after the window is gone."""
    try:
        for job in app.tk.splitlist(app.tk.call("after", "info")):
            app.tk.call("after", "cancel", job)
        app.destroy()
    except Exception:
        pass            # already destroyed by the test
    import gc
    import tkinter
    if tkinter._default_root in (None, app):      # destroy() clears it
        tkinter._default_root = app.__dict__.get("previous_root")     # as other tests left it
    gc.collect()       # free Tk variables here, on this thread, not later on a worker thread


def build_window(settings=None, features=None):
    """The real window layout, hidden, with no controller, tray, hotkey or background threads."""
    import queue
    import tkinter
    import customtkinter as ctk
    A = load()
    previous = tkinter._default_root
    tkinter._default_root = None      # another test's leftover root must not own this window's images

    class Window(A.App):
        def __init__(self):
            ctk.CTk.__init__(self)
            self.withdraw()
            self.settings = A.load_settings()
            self.settings.update(settings or {})
            self._cap_on_mhz = 3800
            self._icon_img = A.make_icon()
            self.ui_queue = queue.Queue()
            self._hw = {"cpu": "", "model": "", "gpu": ""}
            self._hw_gpu_state = None
            self._spin_job = None
            self.tray = None
            self.support = A.capabilities.detect("")
            self.features = features or A.hardware.Features()
            self.ctrl = FakeController()
            self._schedule_save = lambda: None
            self._build()

    window = Window()
    window.previous_root = previous
    return window
