"""The Argus window: start-up of the parts, layout, polling and the tray. Importing this starts nothing."""
import copy
import ctypes
import logging
import os
import queue
import sys
import threading
import time

import win32event

from argus import app_identity, priority, spike_log, startup_timing
from argus.app_paths import APP_DIR, LAUNCHER, STATE_PATH

import customtkinter as ctk

from argus.controller import Controller, MODE_AUTO, MODE_BIOS, MODE_MANUAL, MODE_TARGET, TICK_S
from argus.hp_bios import LEVEL_MAX
from argus import ui_widgets as ui
from argus import sessions
from argus import session_end
from argus import hotkey
from argus import cpu_info
from argus.icon_art import make_icon
from argus.version import __version__
from argus import capabilities
from argus import hardware
from argus.overlay import GameOverlay
from argus.app_settings import MAX_RPM, MODE_LABELS, TABS, load_settings, save_settings
from argus.tab_fans import FansTab
from argus.tab_game import GameTab
from argus.tab_profiles import ProfilesTab
from argus.tab_gpu import GpuTab
from argus.tab_battery import BatteryTab
from argus.tab_history import HistoryTab
from argus.tab_settings import SettingsTab
from argus.ui_widgets import BG, C_CPU, C_FAN, C_GPU, GREEN, MUTED, ORANGE, RED, SURFACE_2, TEXT, YELLOW

log = logging.getLogger("argus")
_mark = startup_timing.mark
_mark("imports")
_SHOW_EVENT = None             # given to run()


class App(FansTab, GameTab, ProfilesTab, GpuTab, BatteryTab, HistoryTab, SettingsTab,
          ctk.CTk):
    _closing = False               # set by quit_app: the loops must not touch the window after it

    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.settings = load_settings()
        _mark("settings")
        # the cap the "Cap CPU" switch applies: the configured value, else this CPU's base clock
        self._cap_on_mhz = self.settings.get("game_cpu_cap_mhz") or cpu_info.base_mhz() or 3000
        self.title("Argus")
        # Fit the screen's work area (taskbar excluded) and start near the top.
        import ctypes.wintypes as _wt
        _wa = _wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(_wa), 0)   # SPI_GETWORKAREA
        _scale = ctypes.windll.user32.GetDpiForSystem() / 96
        _h = min(880, int((_wa.bottom - _wa.top) / _scale) - 50)
        self.geometry(f"560x{_h}+{int(_wa.left / _scale) + 40}+{int(_wa.top / _scale) + 10}")
        self.minsize(520, 700)
        self.configure(fg_color=BG)
        self._icon_img = make_icon()
        from PIL import ImageTk
        self._tk_icon = ImageTk.PhotoImage(self._icon_img)
        self.iconphoto(True, self._tk_icon)
        # CustomTkinter swaps in its own blue-square icon ~200 ms after start-up; put ours back
        self.after(400, self._set_window_icon)
        self.after(600, self._set_taskbar_identity)
        self._dark_title_bar()
        _mark("window")

        self.ui_queue = queue.Queue()
        self._stop_show_evt = win32event.CreateEvent(None, True, False, None)   # wakes _wait_show_requests on quit
        self._hw = {"cpu": "", "model": "", "gpu": ""}
        self._hw_gpu_state = None
        self._spin_job = None
        self._spike = spike_log.SpikeLog()     # diagnostics: CPU temp/power/clock around window shows and jumps
        self.tray = None
        self.support = capabilities.detect(self.settings["unverified_ok"])
        self.features = hardware.detect(self.support)
        self.ctrl = Controller(dict(copy.deepcopy(self.settings), _state_path=STATE_PATH), self.support)
        _mark("controller_created")
        self._build()
        _mark("build_total")
        self.ctrl.start()
        _mark("ctrl_started")
        self._setup_tray()
        _mark("tray")
        if self.settings["folders_notice"]:
            log.info("upgraded: no default games folder is searched any more; add yours under Game tab > Folders")
            self.after(5000, lambda: self._notify("Check your game folders", "Argus no longer searches a default "
                                                  "games folder. Add yours: Game tab > Folders."))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        if "--minimized" in sys.argv and self.tray:
            self.withdraw()
        if not self.settings["welcome_done"]:
            self.after(1500, self.open_welcome)     # shows the window too: the installer starts Argus minimised
        threading.Thread(target=self._wait_show_requests, daemon=True).start()
        threading.Thread(target=self._detect_hardware, name="hw-detect", daemon=True).start()
        self._poll_job = self.after(400, self._poll)
        self._pump()
        self._anim_on = False
        self._spin_t = time.monotonic()
        self._spin_loop()
        session_end.start(self._on_session_end, on_resume=self.ctrl.note_resume)
        self._omen = hotkey.OmenKeyListener(lambda: self.ui_queue.put(self.on_omen_key))
        self._omen.start()
        self.bind('<Map>', lambda e: e.widget is self and self._kick_poll())

    def _set_window_icon(self):
        try:
            self.iconbitmap(os.path.join(APP_DIR, "argus.ico"))
        except Exception:
            log.exception("window icon failed")

    def _set_taskbar_identity(self):
        """Tell Windows this window is 'Argus' and how to start it again, so 'Pin to taskbar' pins Argus
        (with its icon) instead of pythonw.exe. Best effort: a failure only means pinning stays as before."""
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            ok = app_identity.set_window_identity(hwnd, app_identity.relaunch_command(LAUNCHER),
                                                  os.path.join(APP_DIR, "argus.ico"))
            if not ok:
                log.warning("taskbar identity could not be set; pinning to the taskbar may not work")
        except Exception:
            log.exception("taskbar identity failed")

    def _dark_title_bar(self):
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            v = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(v), 4)   # immersive dark
            col = ctypes.c_int(0x00140F0D)                                              # caption = BG (BGR)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(col), 4)
        except Exception:
            pass

    def _wait_show_requests(self):
        """Block (no wake-ups) until another launch asks us to show the window, or until quit."""
        while True:
            try:
                r = win32event.WaitForMultipleObjects([_SHOW_EVENT, self._stop_show_evt], False,
                                                      win32event.INFINITE)
            except Exception:
                log.exception("show-request wait failed")
                time.sleep(1)
                continue
            if r == win32event.WAIT_OBJECT_0:
                self.ui_queue.put(self.show_window)
            elif r == win32event.WAIT_OBJECT_0 + 1:
                return                     # quitting
            else:
                time.sleep(1)              # abandoned/failed: never spin

    # ---- detected hardware (header sub-title) ---------------------------------
    def _detect_hardware(self):
        """Background thread: CPU / model / GPU names from WMI. Never raises, never blocks the UI."""
        cpu = model = ""
        gpus = []
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            try:
                svc = win32com.client.Dispatch("WbemScripting.SWbemLocator").ConnectServer(".", "root\\cimv2")

                def names(cls, prop):
                    try:
                        return [str(getattr(o, prop) or "") for o in svc.ExecQuery(f"SELECT {prop} FROM {cls}")]
                    except Exception:
                        return []
                cpu = (names("Win32_Processor", "Name") or [""])[0]
                model = (names("Win32_ComputerSystem", "Model") or [""])[0]
                if not ui.clean_model_name(model):
                    model = (names("Win32_ComputerSystemProduct", "Name") or [""])[0]
                gpus = names("Win32_VideoController", "Name")
            finally:
                pythoncom.CoUninitialize()
        except Exception:
            log.warning("hardware detection failed", exc_info=True)
            return
        info = (ui.clean_cpu_name(cpu), ui.clean_model_name(model), ui.pick_gpu(gpus))
        self.ui_queue.put(lambda: self._set_hw(*info))

    def _set_hw(self, cpu=None, model=None, gpu=None):
        for k, v in (("cpu", cpu), ("model", model), ("gpu", gpu)):
            if v is not None:
                self._hw[k] = v
        self._cfg(self.hw_lbl, text=ui.header_text(self._hw["cpu"], self._hw["model"], self._hw["gpu"]))

    # ---- layout -----------------------------------------------------------
    def _build(self):
        pad = 16
        # Header ---------------------------------------------------------------
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=pad, pady=(14, 10))
        logo = ctk.CTkImage(self._icon_img, size=(34, 34))
        ctk.CTkLabel(head, image=logo, text="").pack(side="left")
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left", padx=(10, 0))
        ctk.CTkLabel(titles, text="Argus", font=("Segoe UI Semibold", 18),
                     text_color=TEXT, height=22).pack(anchor="w")
        self.hw_lbl = ctk.CTkLabel(titles, text=ui.header_text(), font=("Segoe UI", 11),
                                   text_color=MUTED, height=16)
        self.hw_lbl.pack(anchor="w")
        self.status = ctk.CTkLabel(head, text="  ●  starting  ", font=("Segoe UI Semibold", 12),
                                   fg_color=SURFACE_2, corner_radius=12, text_color=MUTED, height=28)
        self.status.pack(side="right")
        self.batt_chip = ctk.CTkLabel(head, text="", font=("Segoe UI Semibold", 12), fg_color=SURFACE_2,
                                      corner_radius=12, text_color=MUTED, height=28)
        self.batt_chip.pack(side="right", padx=(0, 8))

        self._head = head
        self.banner = ctk.CTkFrame(self, fg_color=SURFACE_2, corner_radius=12, border_width=1, border_color=ORANGE)
        self.banner_lbl = ctk.CTkLabel(self.banner, text="", font=("Segoe UI Semibold", 12), text_color=TEXT,
                                       justify="left", anchor="w", wraplength=440)
        self.banner_lbl.pack(side="left", fill="x", expand=True, padx=12, pady=8)
        ui.ghost_button(self.banner, "✕", self._hide_banner, width=28).pack(side="right", padx=8)
        self._banner_job = None

        # Live dashboard ---------------------------------------------------------
        dash = ctk.CTkFrame(self, fg_color="transparent")
        dash.pack(fill="x", padx=pad - 5)
        for i in range(3):
            dash.grid_columnconfigure(i, weight=1, uniform="d")
        c1, c2 = ui.Card(dash), ui.Card(dash)
        c1.grid(row=0, column=0, padx=5, sticky="nsew")
        c2.grid(row=0, column=1, padx=5, sticky="nsew")
        self.g_cpu = ui.RingGauge(c1, "CPU")
        self.g_cpu.pack(fill="both", expand=True, padx=3, pady=3)
        self.g_gpu = ui.RingGauge(c2, "GPU")
        self.g_gpu.pack(fill="both", expand=True, padx=3, pady=3)
        fans = ctk.CTkFrame(dash, fg_color="transparent")
        fans.grid(row=0, column=2, padx=5, sticky="nsew")
        fc1, fc2 = ui.Card(fans), ui.Card(fans)
        fc1.pack(fill="both", expand=True, pady=(0, 5))
        fc2.pack(fill="both", expand=True, pady=(5, 0))
        self.t_f1 = ui.FanTile(fc1, "CPU fan", MAX_RPM)
        self.t_f1.pack(fill="both", expand=True, padx=3, pady=3)
        self.t_f2 = ui.FanTile(fc2, "GPU fan", MAX_RPM)
        self.t_f2.pack(fill="both", expand=True, padx=3, pady=3)

        gcard = ui.Card(self)
        gcard.pack(fill="x", padx=pad, pady=(10, 0))
        legend = ctk.CTkFrame(gcard, fg_color="transparent")
        legend.pack(fill="x", padx=14, pady=(10, 0))
        ctk.CTkLabel(legend, text="LAST 4 MINUTES", font=("Segoe UI Semibold", 11),
                     text_color=MUTED).pack(side="left")
        for text, col in (("Fan %", C_FAN), ("GPU", C_GPU), ("CPU", C_CPU)):
            ctk.CTkLabel(legend, text=f"●  {text}", text_color=col,
                         font=("Segoe UI Semibold", 11)).pack(side="right", padx=(10, 0))
        self.graph = ui.LiveGraph(gcard, n=480, height=108)
        self.graph.pack(fill="x", padx=6, pady=(0, 8))

        # Tabs -----------------------------------------------------------------
        self.tab_btn = ui.segmented(self, list(TABS), self._show_tab, height=34)
        self.overlay = GameOverlay(self, self.settings.get("overlay_corner", "Top left"))
        self.tab_btn.pack(fill="x", padx=pad, pady=(12, 8))
        self.tab_area = ctk.CTkFrame(self, fg_color="transparent")
        self.tab_area.pack(fill="both", expand=True, padx=pad, pady=(0, 14))
        self.tabs = {name: ui.Card(self.tab_area) for name in TABS}
        self._build_fans_tab(self.tabs["Fans"])
        _mark("build_fans")
        self._build_game_tab(self.tabs["Game"])
        _mark("build_game")
        self._build_profiles_tab(self.tabs["Profiles"])
        _mark("build_profiles")
        self._build_gpu_tab(self.tabs["GPU"])
        _mark("build_gpu")
        self._build_battery_tab(self.tabs["Battery"])
        _mark("build_battery")
        self._build_history_tab(self.tabs["History"])
        _mark("build_history")
        self._build_settings_tab(self.tabs["Settings"])
        _mark("build_settings")
        self.tab_btn.set("Fans")
        self._show_tab("Fans")

    def _show_tab(self, name):
        for t in self.tabs.values():
            t.pack_forget()
        self.tabs[name].pack(fill="both", expand=True)
        if name == "History":
            self._refresh_history()

    def _show_banner(self, text, color):
        self.banner.configure(border_color=color)
        self.banner_lbl.configure(text=text)
        self.banner.pack(fill="x", padx=16, pady=(0, 8), after=self._head)
        if self._banner_job:
            self.after_cancel(self._banner_job)
        self._banner_job = self.after(20000, self._hide_banner)

    def _hide_banner(self):
        self.banner.pack_forget()
        self._banner_job = None

    # Fans tab ---------------------------------------------------------------
    def _build_support_banner(self, tab):
        """Shown only on a laptop Argus may not (yet) control."""
        text = self.support.message()
        if not text:
            return
        box = self.support_box = ctk.CTkFrame(tab, fg_color=SURFACE_2, corner_radius=12)
        box.pack(fill="x", padx=14, pady=(10, 0))
        ctk.CTkLabel(box, text=text, justify="left", wraplength=470, text_color=YELLOW,
                     font=("Segoe UI", 12)).pack(anchor="w", padx=14, pady=10)
        if self.support.status == capabilities.UNVERIFIED:
            ctk.CTkButton(box, text="Allow Argus to control this laptop",
                          command=self.on_allow_model).pack(anchor="w", padx=14, pady=(0, 10))

    def on_allow_model(self):
        from tkinter import messagebox
        if not messagebox.askyesno("Untested model", (
                "Argus has not been tested on this model. It will change fan speeds and Windows power "
                "settings. Fans are kept above a minimum speed and HP Performance mode stays off.\n\n"
                "Watch temperatures closely. Allow it?"), icon="warning", parent=self):
            return
        self.settings["unverified_ok"] = self.support.board
        save_settings(self.settings)
        self.ctrl.send("allow_model", self.support.board)
        self.support_box.destroy()

    def on_omen_key(self):
        """OMEN key pressed: flip the firmware's max-fan override on/off."""
        if not self.settings.get("omen_key", True):
            return
        on = not self.ctrl.snapshot().get("maxfan")
        log.info("OMEN key pressed: max fans %s", "on" if on else "off")
        self.ctrl.send("maxfan", on)
        self._notify("Max fans ON" if on else "Max fans OFF",
                     "Full speed until you press the OMEN key again." if on else "Back to your fan mode.")

    def _notify(self, title, message):
        if self.tray:
            try:
                self.tray.notify(message, title)
            except Exception:
                log.exception("tray notify failed")

    _save_job = None

    def _schedule_save(self):
        if self._save_job:
            self.after_cancel(self._save_job)
        self._save_job = self.after(800, lambda: save_settings(self.settings))

    # ---- live updates -----------------------------------------------------
    def _cfg(self, widget, **kw):
        """configure() only when something changed (every call repaints the widget)."""
        cache = self.__dict__.setdefault("_cfg_cache", {})
        key = tuple(sorted(kw.items()))
        if cache.get(widget) != key:
            cache[widget] = key
            widget.configure(**kw)

    _ui_eco = False

    def _sync_eco(self, visible):
        """Efficiency mode for THIS (UI) thread only, and only while the window is in the tray. Remembered
        only when Windows accepted it, so a refused 'off' is simply tried again on the next poll."""
        want = not visible
        if want != self._ui_eco:
            try:
                if priority.set_eco_this_thread(want) or os.environ.get("ARGUS_DRY_RUN") == "1":
                    self._ui_eco = want
            except Exception:
                pass

    def _trim_if_hidden(self):
        try:
            if self.state() in ("withdrawn", "iconic"):
                ui.trim_memory()
        except Exception:
            pass

    def _kick_poll(self):
        """Window just became visible: refresh now instead of waiting out the slow hidden poll."""
        try:
            self.ctrl.wake()
        except Exception:
            pass
        self._ensure_spin()
        job = getattr(self, "_poll_job", None)
        if job:
            self.after_cancel(job)
        self._poll_job = self.after(30, self._poll)
        for ms in (120, 500):              # panels that missed the first paint (window just shown)
            self.after(ms, ui.redraw_all)

    def _set_status(self, text, color):
        self._cfg(self.status, text=f"  ●  {text}  ", text_color=color)

    def _poll(self):
        if self._closing:
            return
        try:
            delay = self._poll_once()
            startup_timing.on_poll(self.ctrl, log)     # best effort, never raises; no-op after the first summary
        except Exception:
            log.exception("UI poll failed")
            delay = 1000
        if not self._closing:
            self._poll_job = self.after(delay, self._poll)     # reschedule, whatever went wrong

    def _run_queued(self):
        """Run actions other threads queued for the UI (show window, tray menu, hotkey...)."""
        while not self._closing:
            try:
                action = self.ui_queue.get_nowait()
            except queue.Empty:
                return
            try:
                action()
            except Exception:
                log.exception("queued UI action failed")

    def _pump(self):
        # The status poll is slow while the window is hidden; queued requests (Show from the
        # shortcut or tray, the OMEN key) must still be answered right away.
        now = time.monotonic()
        gap = now - getattr(self, "_pump_t", now)
        self._pump_t = now
        due = getattr(self, "_pump_due", 0.15)
        if 3.0 < gap - due < 60:                 # diagnostic: the event loop was blocked (longer = PC slept)
            log.warning("UI thread was unresponsive for %.1f s", gap)
        self._run_queued()
        if self._closing:
            return
        # quick while the window is up; relaxed (fewer wake-ups) while it sits in the tray
        ms = 150 if self.state() not in ("withdrawn", "iconic") else 1000
        self._pump_due = ms / 1000
        self.ctrl.ui_beat = (time.monotonic(), threading.get_ident(), self._pump_due)
        self.after(ms, self._pump)

    def _spin_loop(self):
        """Fan glyph animation at ~25 fps (sprite swap, nearly free); idle otherwise. While the window
        is hidden/minimised it stops re-arming (no wake-ups); _ensure_spin() restarts it."""
        self._spin_job = None
        delay = 400
        try:
            now = time.monotonic()
            dt, self._spin_t = now - self._spin_t, now
            if self._anim_on:
                self.t_f1.spin(dt)
                self.t_f2.spin(dt)
                delay = 80                  # ~12 fps: the glyph turns by elapsed time, so speed is unchanged
        except Exception:
            log.exception("fan animation failed")
        try:
            if self.state() in ("withdrawn", "iconic"):
                return                      # hidden: stay parked until shown again
        except Exception:
            pass                            # can't tell: keep running
        self._spin_job = self.after(delay, self._spin_loop)

    def _ensure_spin(self):
        """(Re)start the animation loop if it parked itself while the window was hidden."""
        if self._spin_job is None:
            self._spin_t = time.monotonic()
            self._spin_job = self.after(40, self._spin_loop)

    def _poll_once(self):
        self._run_queued()
        if self._closing:              # the queued action was Quit
            return 0
        now = time.monotonic()
        visible = self.state() not in ("withdrawn", "iconic")
        if visible != self.ctrl.ui_visible:
            if visible:
                self.ctrl.wake()                # a slow idle tick must not keep the freshly shown window waiting
            else:
                self.ctrl.ui_visible = False
                self.after(3000, self._trim_if_hidden)      # let the hide settle, then give memory back
        self._sync_eco(visible)
        st = self.ctrl.snapshot()
        try:
            for line in self._spike.update(now, st, visible):
                log.info("%s", line)
        except Exception:
            pass                            # diagnostics only: never let it disturb the UI poll
        if visible:
            self._ensure_spin()             # belt and braces: never leave the fans frozen
            ui.redraw_dirty()
        # The controller publishes a new snapshot every tick: the same one again (and the window state
        # unchanged) carries nothing new, so skip the whole widget update.
        if (st.get("ready") and st.get("t") is not None and st.get("t") == getattr(self, "_last_t", None)
                and visible == getattr(self, "_last_visible", None)
                and now - getattr(self, "_full_t", 0) < 5):
            return (3000 if st.get("on_battery") and not st.get("boosting") else 2000) if not visible else 250
        self._last_visible = visible
        self._full_t = now
        gn = st.get("gpu_name")
        if gn and gn != self._hw_gpu_state:    # the live GPU name beats the WMI guess
            self._hw_gpu_state = gn
            self._set_hw(gpu=ui.clean_gpu_name(gn))
        if st.get("error"):
            self._set_status("error", RED)
            self._cfg(self.auto_info, text=st["error"], text_color=RED)
        elif st.get("ready"):
            cpu, gpu = st.get("cpu"), st.get("gpu")
            f1, f2 = st.get("fan1"), st.get("fan2")
            fan_pct = None if f1 is None else min(100, max(f1, f2 or 0) / LEVEL_MAX * 100)
            if visible:
                ppt, cmhz = st.get("ppt"), st.get("cpu_mhz")
                self.g_cpu.set(cpu, sub=(ui.cpu_sub(ppt, cmhz) or
                                         ("slow sensor" if st.get("cpu_source") == "ACPI" else "")))
                if gpu is not None:
                    gw, gmhz = st.get("gpu_w"), st.get("gpu_mhz")
                    self.g_gpu.set(gpu, sub=(ui.gpu_sub(gw, gmhz) or "awake"))
                elif st.get("gpu_awake") is False:
                    self.g_gpu.set(None, text="Asleep", sub="powered off", asleep=True)
                else:
                    self.g_gpu.set(None, text="—", sub="" if self.settings["monitor_gpu"] else "hidden")
                self.t_f1.set(None if f1 is None else f1 * 100)
                self.t_f2.set(None if f2 is None else f2 * 100)
                self._anim_on = not st.get("on_battery")     # fan animation only on the charger
            else:
                self._anim_on = False
            t_now = st.get("t")
            prev_t = getattr(self, "_last_t", None)
            if t_now != prev_t:
                self._last_t = t_now
                # Polling is slower while hidden: repeat the sample so the graph's time scale holds.
                n = 1 if (prev_t is None or t_now is None) else max(1, min(8, round((t_now - prev_t) / TICK_S)))
                for _ in range(n):
                    self.graph.push(cpu, gpu, fan_pct)

            self._handle_alerts(st)
            self._update_battery(st.get("battery"))
            self._update_overlay(st)
            self._handle_session_done(st)
            game = st.get("game")
            self._update_battery_warning(st)
            if visible and self.tabs["Profiles"].winfo_ismapped():
                self._update_profile_status(st)
            if game and st.get("boosting"):
                bits = [st.get("profile") or game]
                if st.get("perf"):
                    bits.append("Performance")
                if st.get("cap_mhz"):
                    bits.append(f"CPU {st['cap_mhz']} MHz" + (" ▼" if st.get("gov_lowered") else ""))
                if st.get("max_state"):
                    bits.append(f"Max state {st['max_state']}%")
                tgt = st.get("target")
                if tgt and tgt[0] >= LEVEL_MAX:
                    bits.append("fans MAX")
                self._cfg(self.game_status, text="Boosting · " + " · ".join(bits), text_color=ORANGE)
            elif game:
                self._cfg(self.game_status, text=f"Detected: {game}", text_color=MUTED)
            else:
                self._cfg(self.game_status, text="Waiting for a game", text_color=MUTED)

            mode_name = MODE_LABELS[st.get("mode", MODE_BIOS)]
            if st.get("critical"):
                self._set_status("HOT · full speed", RED)
            elif st.get("boosting") and st.get("battery_saving"):
                self._set_status("Game Boost · battery", YELLOW)
            elif st.get("boosting"):
                self._set_status("Game Boost", ORANGE)
            elif st.get("guard_mhz"):
                self._set_status(f"Heat guard · {st['guard_mhz'] / 1000:.1f} GHz", ORANGE)
            elif st.get("battery_saving"):
                self._set_status(f"{mode_name} · battery", YELLOW)
            elif st.get("maxfan"):
                self._set_status("Fans locked at max", ORANGE)
            else:
                self._set_status(mode_name, GREEN)
            if bool(st.get("maxfan")) != bool(self.max_sw.get()):
                self.max_sw.select() if st.get("maxfan") else self.max_sw.deselect()

            tgt = st.get("target")
            ctrl_t = st.get("ctrl_temp")
            if st.get("mode") == MODE_AUTO and visible:
                if self.settings["fans_linked"]:
                    self.curve.set_live(ctrl_t, tgt[0] * 100 if tgt else None)
                    if ctrl_t is not None and tgt:
                        self._cfg(self.auto_info,
                            text=f"Both fans follow {ctrl_t:.0f}°C (smoothed hottest of CPU/GPU) → {tgt[0] * 100:,} RPM",
                            text_color=MUTED)
                else:
                    tc = st.get("ctrl_cpu")
                    tg = st.get("ctrl_gpu") if st.get("ctrl_gpu") is not None else tc
                    if self._editing == "curve":
                        self.curve.set_live(tc, tgt[0] * 100 if tgt else None)
                    else:
                        self.curve.set_live(tg, tgt[1] * 100 if tgt else None)
                    if tgt and tc is not None:
                        gsrc = "GPU" if st.get("ctrl_gpu") is not None else "CPU (GPU asleep)"
                        self._cfg(self.auto_info,
                            text=f"CPU fan: {tc:.0f}°C → {tgt[0] * 100:,} RPM   ·   GPU fan: {tg:.0f}°C {gsrc} → {tgt[1] * 100:,} RPM",
                            text_color=MUTED)
            if st.get("mode") == MODE_TARGET and visible:
                tgt2 = st.get("target")
                if ctrl_t is not None and tgt2:
                    diff = ctrl_t - st.get("target_c", 80)
                    state = "holding" if abs(diff) <= 1.5 else ("speeding up" if diff > 0 else "easing down")
                    self._cfg(self.target_info,
                              text=f"Now {ctrl_t:.0f}°C (hottest of CPU/GPU) · fans {tgt2[0] * 100:,} RPM · {state}")
                else:
                    self._cfg(self.target_info, text="Waiting for temperatures…")
            drr_txt = f"\nDynamic refresh: {st['drr_status']}" if st.get("drr_status") else ""
            self._cfg(self.sensor_info,
                text=f"CPU sensor: {st.get('cpu_source') or '—'}   ·   NVIDIA service: {st.get('nv_service') or '—'}"
                     f"{drr_txt}", justify="left")
            if self.tray and now - getattr(self, "_tray_t", 0) > 3:
                self._tray_t = now
                title = (f"Argus\nCPU {cpu if cpu is not None else '—'}°C  "
                                   f"GPU {gpu if gpu is not None else '—'}°C\n"
                                   f"Fans {f1 * 100 if f1 is not None else '—'} / "
                                   f"{f2 * 100 if f2 is not None else '—'} RPM")[:127]
                if title != self.tray.title:       # each assignment is a shell call
                    self.tray.title = title
        # On battery (not gaming) refresh the window once a second instead of 4x.
        economy = st.get("on_battery") and not st.get("boosting")
        if not visible:
            return 3000 if economy else 2000
        return 1000 if economy else 400

    _last_alert_seq = 0
    _last_session_seq = 0

    def _handle_alerts(self, st):
        for a in st.get("alerts") or []:
            if a["seq"] <= self._last_alert_seq:
                continue
            self._last_alert_seq = a["seq"]
            col = RED if a["severity"] == "critical" else ORANGE
            self._show_banner(f"⚠  {a['title']}  ·  {a['time']}\n{a['message']}", col)
            if self.tray:
                try:
                    self.tray.notify(a["message"], a["title"])
                except Exception:
                    log.exception("tray notify failed")

    def _handle_session_done(self, st):
        done = st.get("session_done")
        if not done or done[0] <= self._last_session_seq:
            return
        self._last_session_seq = done[0]
        if self.tabs["History"].winfo_ismapped():
            self._refresh_history()
        if not self.settings.get("show_report", True):
            return
        try:
            reasons = sessions.needs_attention(sessions.load(done[1])["summary"])
        except Exception:
            log.exception("could not check the session")
            reasons = []
        if reasons:
            log.info("session needs attention (%s): showing the report", "; ".join(reasons))
            self.open_report(done[1])
        else:
            log.info("session %s saved: nothing needs attention, report not shown", os.path.basename(done[1]))

    # ---- tray / exit ------------------------------------------------------
    def _setup_tray(self):
        try:
            import pystray
        except ImportError:
            return
        self._pystray = pystray
        self.tray = pystray.Icon("Argus", self._icon_img, f"Argus {__version__}",
                                 menu=self._tray_menu())
        self.tray.run_detached()

    def _tray_menu(self):
        ps = self._pystray
        q = self.ui_queue

        def mode_item(mode):
            return ps.MenuItem(MODE_LABELS[mode], lambda: q.put(lambda: self.set_mode(mode)),
                               checked=lambda item: self.settings["mode"] == mode, radio=True)

        return ps.Menu(
            ps.MenuItem("Show", lambda: q.put(self.show_window), default=True),
            ps.Menu.SEPARATOR,
            mode_item(MODE_BIOS), mode_item(MODE_AUTO), mode_item(MODE_MANUAL), mode_item(MODE_TARGET),
            ps.Menu.SEPARATOR,
            ps.MenuItem("Open NVIDIA Control Panel", lambda: self.ctrl.send("nv_control_panel")),
            ps.MenuItem("Restore everything to HP defaults", lambda: q.put(self.on_restore_all)),
            ps.Menu.SEPARATOR,
            ps.MenuItem("Exit (hand fans back to HP)", lambda: q.put(self.quit_app)),
        )

    def _update_tray_menu(self):
        if self.tray:
            try:
                self.tray.update_menu()
            except Exception:
                pass

    def _fade_in(self, step=1):
        """Fade the window in over ~160 ms once its panels have been drawn."""
        steps = 4
        try:
            self.attributes("-alpha", min(1.0, step / steps))
            if step < steps:
                self.after(40, lambda: self._fade_in(step + 1))
        except Exception:
            log.exception("fade failed")
            self.attributes("-alpha", 1.0)

    def show_window(self):
        """Bring the window to the front. Windows refuses plain focus requests from a background
        (here also elevated) process, so the window would open behind other apps: pulse
        'topmost' to put it above them, and borrow the foreground thread's input state so
        SetForegroundWindow is allowed. (Do NOT fake an Alt key tap for this: it puts the window
        into menu mode, which freezes Tk's event loop until the user clicks.)"""
        was_hidden = self.state() in ("withdrawn", "iconic")
        self._ensure_spin()
        if was_hidden:
            self.attributes("-alpha", 0.0)        # stay invisible until painted: no white flash
        self.deiconify()
        if self.state() == "iconic":
            self.state("normal")
        self.update_idletasks()
        self.lift()
        if was_hidden:
            self.after(200, self._fade_in)
            self.after(900, lambda: self.attributes("-alpha", 1.0))      # never leave it see-through
        for ms in (120, 500):
            self.after(ms, ui.redraw_all)
        self.attributes("-topmost", True)
        self.after(300, lambda: self.attributes("-topmost", False))
        try:
            u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
            hwnd = u32.GetParent(self.winfo_id()) or self.winfo_id()
            fg_tid = u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), None)
            my_tid = k32.GetCurrentThreadId()
            if fg_tid and fg_tid != my_tid:
                u32.AttachThreadInput(fg_tid, my_tid, True)
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
            if fg_tid and fg_tid != my_tid:
                u32.AttachThreadInput(fg_tid, my_tid, False)
        except Exception:
            log.exception("bring to front failed")
        self.focus_force()

    def on_close(self):
        if self.settings["close_to_tray"] and self.tray:
            self.withdraw()
        else:
            self.quit_app()

    def _on_session_end(self):
        """Windows is shutting down / signing out (runs on the watcher thread, not the UI thread).
        Hand everything back before the process is killed."""
        try:
            save_settings(self.settings)
        except Exception:
            log.exception("save on session end failed")
        self.ctrl.stop(timeout=20)     # fans -> BIOS, CPU cap off (power worker flush <= 15 s), NVIDIA service restarted
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass

    def quit_app(self):
        self._closing = True
        try:
            win32event.SetEvent(self._stop_show_evt)
        except Exception:
            pass
        self._omen.stop()
        save_settings(self.settings)
        self.ctrl.stop()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.destroy()


def run(show_event):
    """Build the window and run it. show_event: set by a second launch to bring the window up."""
    global _SHOW_EVENT
    _SHOW_EVENT = show_event
    App().mainloop()
