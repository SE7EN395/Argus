"""The Settings tab and its switches."""
import logging

import customtkinter as ctk
from argus import diagnostics
from argus import system_tools
from argus import ui_widgets as ui
from argus import welcome
from argus.app_paths import DATA_DIR, LOG_PATH
from argus.app_settings import save_settings
from argus.control_constants import MODE_BIOS
from argus.ui_widgets import BORDER, DIM, MUTED, SURFACE_2, TEXT
from argus.version import __version__

log = logging.getLogger("argus")


class SettingsTab:
    """Mixed into App."""

    # Settings tab ---------------------------------------------------------------
    def _build_settings_tab(self, tab):
        body = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=8, pady=8)
        rows = [
            ("batt_cb", "Battery mode", "Unplugged: no Performance mode or max fans; warns when you game.",
             self.settings["battery_mode"], self.on_batt_cb, None),
            ("batt_hz_cb", "Dynamic refresh rate on battery (when supported)",
             "Uses Windows' 60–144 Hz dynamic mode if the screen allows it; otherwise stays at 144 Hz.",
             self.settings["battery_refresh"], self.on_batt_hz_cb, None),
            ("nv_cb", "Let the NVIDIA GPU sleep on the desktop",
             "NVIDIA's background service runs only while gaming.", self.settings["nvidia_sleep"],
             self.on_nv_cb, lambda m: ui.ghost_button(m, "NVIDIA CP", lambda: self.ctrl.send("nv_control_panel"),
                                                      width=86)),
            ("gpu_cb", "Show GPU temperature on the desktop",
             "Also shows its power and clock. Only read while the GPU is already awake — never wakes it.",
             self.settings["monitor_gpu"],
             self.on_gpu_cb, None),
            ("guard_cb", "Heat guard outside games",
             "If the CPU stays above the limit for 30 s with no game running (an installer, a big unzip), "
             "Argus lowers its top speed until it cools. Games use their own settings.",
             self.settings["heat_guard"], self.on_guard_cb,
             lambda m: ctk.CTkOptionMenu(m, values=self.GUARD_LIMITS, width=86, height=26,
                                         command=self.on_guard_limit, fg_color=SURFACE_2,
                                         button_color=BORDER, dropdown_fg_color=SURFACE_2,
                                         variable=ctk.StringVar(value=f"{self.settings['heat_guard_c']} °C"))),
            ("cooler_cb", "Cooler idle: stop the CPU boosting outside games",
             "Holds Maximum processor state at 99% and turns processor boost off on AC power when no game is running, so the desktop stays "
             "cooler and quieter. Undone by turning it off or 'Restore everything'.",
             self.settings["cooler_idle"], self.on_cooler_cb, None),
            ("max_sw", "Lock fans at max", "HP firmware full-speed override (always on, loud).", False,
             self.on_maxfan, None),
            ("alerts_cb", "Alerts", "Notify when the CPU/GPU stays too hot, fans stop, or fan control drops.",
             self.settings["alerts_enabled"], self.on_alerts_cb, None),
            ("report_cb", "Show a report when a game needs attention",
             "Opens after a game only if something went wrong (heat limits, throttling, fan dropouts, alerts). "
             "Every session is saved in History either way.",
             self.settings["show_report"], self.on_report_cb, None),
            ("omen_cb", "OMEN key toggles max fans", "Press the OMEN key to flip the fans between your mode and full speed.",
             self.settings["omen_key"], self.on_omen_cb, None),
            ("tray_cb", "Close to tray", "Keep running in the background when the window is closed.",
             self.settings["close_to_tray"], self.on_tray_cb, None),
        ]
        for i, (attr, title, desc, val, cmd, extra) in enumerate(rows):
            if i:
                ui.divider(body).pack(fill="x", pady=6)
            row = ui.SettingRow(body, title, desc, val, cmd, extra=extra)
            row.pack(fill="x")
            setattr(self, attr, row)
        if not self.features.nvidia:            # nothing to manage or read: grey out the NVIDIA rows
            for row in (self.nv_cb, self.gpu_cb):
                for widget in row.winfo_children():
                    if isinstance(widget, (ctk.CTkSwitch, ctk.CTkButton)):
                        widget.configure(state="disabled")
        ui.divider(body).pack(fill="x", pady=6)
        rest = ctk.CTkFrame(body, fg_color="transparent")
        rest.pack(fill="x")
        txt = ctk.CTkFrame(rest, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(txt, text="Restore everything to HP defaults", font=("Segoe UI Semibold", 13),
                     text_color=TEXT, anchor="w").pack(fill="x")
        ctk.CTkLabel(txt, text="Fans back to the BIOS, max-fan lock, Performance mode, CPU cap, game Max "
                               "processor state and Afterburner off, NVIDIA service on. Use it if something feels stuck.",
                     font=("Segoe UI", 11), text_color=MUTED, anchor="w", justify="left",
                     wraplength=330).pack(fill="x")
        ui.ghost_button(rest, "Restore", self.on_restore_all, width=80).pack(side="right", padx=(8, 0))
        ui.divider(body).pack(fill="x", pady=6)
        again = ctk.CTkFrame(body, fg_color="transparent")
        again.pack(fill="x")
        ctk.CTkLabel(again, text="Setup", font=("Segoe UI Semibold", 13), text_color=TEXT,
                     anchor="w").pack(side="left", fill="x", expand=True)
        ui.ghost_button(again, "Run setup again", self.open_welcome, width=130).pack(side="right", padx=(8, 0))
        ui.divider(body).pack(fill="x", pady=6)
        diag = ctk.CTkFrame(body, fg_color="transparent")
        diag.pack(fill="x")
        txt2 = ctk.CTkFrame(diag, fg_color="transparent")
        txt2.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(txt2, text="Diagnostics", font=("Segoe UI Semibold", 13), text_color=TEXT,
                     anchor="w").pack(fill="x")
        ctk.CTkLabel(txt2, text="The log shows freezes, fan dropouts and what Game Boost changed.",
                     font=("Segoe UI", 11), text_color=MUTED, anchor="w", justify="left",
                     wraplength=300).pack(fill="x")
        ui.ghost_button(diag, "Data folder", lambda: self._open_path(DATA_DIR), width=92).pack(side="right",
                                                                                              padx=(8, 0))
        ui.ghost_button(diag, "Open log", lambda: self._open_path(LOG_PATH), width=80).pack(side="right")
        share = ctk.CTkFrame(body, fg_color="transparent")
        share.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(share, text="Reporting a problem or your laptop model? Copy a summary to paste into a GitHub "
                                 "issue, and read it before you post it.",
                     font=("Segoe UI", 11), text_color=MUTED, anchor="w", justify="left",
                     wraplength=330).pack(side="left", fill="x", expand=True)
        self.diag_btn = ui.ghost_button(share, "Copy diagnostics", self.on_copy_diagnostics, width=130)
        self.diag_btn.pack(side="right", padx=(8, 0))
        found = "".join(f"{chr(10)}{part}: {what}" for part, what in self.features.summary(self.support))
        ctk.CTkLabel(body, text="Found on this PC" + found, text_color=DIM, font=("Segoe UI", 11),
                     justify="left").pack(anchor="w", pady=(10, 0))
        self.sensor_info = ctk.CTkLabel(body, text="", text_color=DIM, font=("Segoe UI", 11))
        self.sensor_info.pack(anchor="w", pady=(10, 0))
        ctk.CTkLabel(body, text=f"Argus {__version__}", text_color=DIM, font=("Segoe UI", 10)).pack(anchor="w")

    def on_gpu_cb(self):
        self.settings["monitor_gpu"] = bool(self.gpu_cb.get())
        self.ctrl.send("monitor_gpu", self.settings["monitor_gpu"])
        save_settings(self.settings)

    def on_nv_cb(self):
        self.settings["nvidia_sleep"] = bool(self.nv_cb.get())
        self.ctrl.send("nvidia_sleep", self.settings["nvidia_sleep"])
        save_settings(self.settings)

    def on_batt_cb(self):
        self.settings["battery_mode"] = bool(self.batt_cb.get())
        self.ctrl.send("battery_mode", self.settings["battery_mode"])
        save_settings(self.settings)

    def on_batt_hz_cb(self):
        self.settings["battery_refresh"] = bool(self.batt_hz_cb.get())
        self.ctrl.send("battery_refresh", self.settings["battery_refresh"])
        save_settings(self.settings)

    def open_welcome(self):
        self.show_window()
        win = getattr(self, "_welcome", None)
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_force()
            return
        self._welcome = welcome.WelcomeWindow(self)

    def finish_welcome(self):
        if not self.settings.get("welcome_done"):
            self.settings["welcome_done"] = True
        save_settings(self.settings)

    def on_copy_diagnostics(self):
        try:
            text = diagnostics.report(self.support, self.features, self.ctrl.snapshot(), self.settings, LOG_PATH)
            self.clipboard_clear()
            self.clipboard_append(text)
        except Exception:
            log.exception("could not copy the diagnostics")
            self._notify("Could not copy", "The diagnostics could not be put on the clipboard.")
            return
        self.diag_btn.configure(text="Copied")
        self.after(2500, lambda: self.diag_btn.configure(text="Copy diagnostics"))

    def _open_path(self, path):
        try:
            system_tools.open_in_shell(path)
        except OSError:
            log.exception("could not open %s", path)
            self._notify("Could not open it", path)

    GUARD_LIMITS = ["88 °C", "90 °C", "92 °C", "94 °C"]

    def _send_guard(self):
        self.ctrl.send("heat_guard", {k: self.settings[k] for k in
                                      ("heat_guard", "heat_guard_c", "heat_guard_floor_mhz")})
        save_settings(self.settings)

    def on_guard_cb(self):
        self.settings["heat_guard"] = bool(self.guard_cb.get())
        self._send_guard()

    def on_guard_limit(self, label):
        self.settings["heat_guard_c"] = int(label.split()[0])
        self._send_guard()

    def on_cooler_cb(self):
        self.settings["cooler_idle"] = bool(self.cooler_cb.get())
        self.ctrl.send("cooler_idle", {k: self.settings[k] for k in ("cooler_idle", "idle_max_pct")})
        save_settings(self.settings)

    def on_restore_all(self):
        self.set_mode(MODE_BIOS)              # UI + saved mode -> HP Default
        self.ctrl.send("restore_all")
        self._notify("Restored to HP defaults", "Fans, Performance mode, CPU cap, Max processor state and "
                                                "Afterburner reset.")

    def on_omen_cb(self):
        self.settings["omen_key"] = bool(self.omen_cb.get())
        save_settings(self.settings)

    def on_alerts_cb(self):
        self.settings["alerts_enabled"] = bool(self.alerts_cb.get())
        self.ctrl.send("alerts_enabled", self.settings["alerts_enabled"])
        save_settings(self.settings)

    def on_report_cb(self):
        self.settings["show_report"] = bool(self.report_cb.get())
        save_settings(self.settings)

    def on_tray_cb(self):
        self.settings["close_to_tray"] = bool(self.tray_cb.get())
        save_settings(self.settings)
