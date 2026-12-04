"""The Fans tab: mode, target temperature, fan curves and manual speeds."""
import copy
import json

import customtkinter as ctk
from argus import presets
from argus import ui_widgets as ui
from argus.app_settings import CURVE_TEMPS, DEFAULTS, LABEL_MODES, MAX_RPM, MODE_LABELS, save_settings
from argus.control_constants import MODE_AUTO, MODE_BIOS, MODE_MANUAL, MODE_TARGET
from argus.hp_bios import LEVEL_MAX
from argus.ui_widgets import ACCENT, BG, BORDER, DIM, MUTED, RED, SURFACE_2, TEXT, VIOLET


class FansTab:
    """Mixed into App."""

    def _build_fans_tab(self, tab):
        self._build_support_banner(tab)
        top = ctk.CTkFrame(tab, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(top, text="Fan control", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(side="left")
        self.mode_btn = ui.segmented(top, list(MODE_LABELS.values()), self.on_mode, height=30)
        self.mode_btn.pack(side="right")
        self.mode_btn.set(MODE_LABELS[self.settings["mode"]])

        self.panel = ctk.CTkFrame(tab, fg_color="transparent")
        self.panel.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._build_bios_panel()
        self._build_auto_panel()
        self._build_manual_panel()
        self._build_target_panel()
        self._show_panel(self.settings["mode"])

    def _build_bios_panel(self):
        f = self.p_bios = ctk.CTkFrame(self.panel, fg_color="transparent")
        box = ctk.CTkFrame(f, fg_color=SURFACE_2, corner_radius=12)
        box.pack(fill="x", padx=6, pady=8)
        ctk.CTkLabel(box, text="HP firmware is in control", font=("Segoe UI Semibold", 14),
                     text_color=TEXT).pack(anchor="w", padx=14, pady=(12, 2))
        ctk.CTkLabel(box, justify="left", wraplength=470, text_color=MUTED, font=("Segoe UI", 12), text=(
            "Fans run on the HP BIOS's own logic, exactly as without this app. "
            "Switch to Auto to have the fans follow temperature with your own curve.")
        ).pack(anchor="w", padx=14, pady=(0, 12))

    def _build_target_panel(self):
        f = self.p_target = ctk.CTkFrame(self.panel, fg_color="transparent")
        box = ctk.CTkFrame(f, fg_color=SURFACE_2, corner_radius=12)
        box.pack(fill="x", padx=6, pady=8)
        top = ctk.CTkFrame(box, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 0))
        ctk.CTkLabel(top, text="Hold a temperature", font=("Segoe UI Semibold", 14),
                     text_color=TEXT).pack(side="left")
        self.target_val = ctk.CTkLabel(top, text=f"{self.settings['target_temp_c']} °C",
                                       font=("Segoe UI Semibold", 20), text_color=ACCENT)
        self.target_val.pack(side="right")
        ctk.CTkLabel(box, justify="left", wraplength=470, text_color=MUTED, font=("Segoe UI", 12), text=(
            "Pick the temperature you want; the fans speed up or slow down by themselves to hold it, "
            "as quietly as possible. A higher target is quieter but runs hotter. Full speed near the "
            "CPU's limit stays on as a safety.")).pack(anchor="w", padx=14, pady=(4, 6))
        sl = ctk.CTkSlider(box, from_=55, to=90, number_of_steps=35, command=self.on_target,
                           progress_color=ACCENT, button_color=TEXT, fg_color=BORDER)
        sl.set(self.settings["target_temp_c"])
        sl.pack(fill="x", padx=14, pady=(0, 6))
        self.target_info = ctk.CTkLabel(box, text="", text_color=MUTED, font=("Segoe UI", 12), anchor="w")
        self.target_info.pack(fill="x", padx=14, pady=(0, 12))

    def on_target(self, v):
        v = int(round(v))
        self.settings["target_temp_c"] = v
        self.target_val.configure(text=f"{v} °C")
        self.ctrl.send("target_temp", v)
        self._schedule_save()

    def _build_auto_panel(self):
        f = self.p_auto = ctk.CTkFrame(self.panel, fg_color="transparent")
        hdr = ctk.CTkFrame(f, fg_color="transparent")
        hdr.pack(fill="x", padx=6)
        self.sep_sw = ctk.CTkSwitch(hdr, text="Separate CPU / GPU curves", command=self.on_fans_linked,
                                    progress_color=ACCENT, font=("Segoe UI", 12))
        self.sep_sw.pack(side="left")
        if not self.settings["fans_linked"]:
            self.sep_sw.select()
        ui.ghost_button(hdr, "Reset", self.on_curve_reset, width=56).pack(side="right")
        ui.ghost_button(hdr, "Tuning", self.open_tuning, width=64).pack(side="right", padx=(0, 6))
        pre = ctk.CTkFrame(f, fg_color="transparent")
        pre.pack(fill="x", padx=6, pady=(8, 0))
        ctk.CTkLabel(pre, text="Preset", font=("Segoe UI", 12), text_color=MUTED).pack(side="left", padx=(0, 8))
        self.preset_btns = {}
        for name in presets.PRESETS:
            b = ui.ghost_button(pre, name, lambda n=name: self.on_curve_preset(n), width=84)
            b.pack(side="left", padx=(0, 6))
            self.preset_btns[name] = b
        self.preset_lbl = ctk.CTkLabel(pre, text="", font=("Segoe UI", 11), text_color=DIM)
        self.preset_lbl.pack(side="left", padx=(4, 0))
        self.curve_which = ui.segmented(f, ["CPU fan", "GPU fan"], self.on_curve_which, height=26)
        self.curve_which.set("CPU fan")
        self._editing = "curve"
        self._curve_which_row = f
        self.curve = ui.CurveEditor(f, self.settings["curve"], MAX_RPM,
                                    on_change=self.on_curve, on_commit=lambda: save_settings(self.settings),
                                    height=200)
        self.curve.pack(fill="both", expand=True, padx=0, pady=(6, 0))
        self._sync_curve_which()
        self._refresh_presets()
        self.auto_info = ctk.CTkLabel(f, text="", text_color=MUTED, font=("Segoe UI", 11), height=18)
        self.auto_info.pack(anchor="w", padx=8, pady=(2, 4))

    def _build_manual_panel(self):
        f = self.p_manual = ctk.CTkFrame(self.panel, fg_color="transparent")
        ctk.CTkLabel(f, text="Fixed speeds. Fans still go to full speed near the CPU's limit.",
                     text_color=MUTED, font=("Segoe UI", 12)).pack(anchor="w", padx=8, pady=(0, 6))
        self.man_sliders = []
        for i, name in enumerate(("CPU fan", "GPU fan")):
            row = ctk.CTkFrame(f, fg_color=SURFACE_2, corner_radius=12)
            row.pack(fill="x", padx=6, pady=4)
            ctk.CTkLabel(row, text=name, width=70, anchor="w", font=("Segoe UI Semibold", 13),
                         text_color=TEXT).pack(side="left", padx=(14, 0), pady=12)
            val = ctk.CTkLabel(row, text="", width=90, anchor="e", font=("Segoe UI Semibold", 13))
            val.pack(side="right", padx=(0, 14))
            s = ctk.CTkSlider(row, from_=0, to=MAX_RPM, number_of_steps=LEVEL_MAX,
                              command=lambda v, i=i: self.on_manual(i, v), progress_color=VIOLET,
                              button_color=TEXT, button_hover_color="#ffffff", fg_color=BORDER)
            s.set(self.settings["manual"][i])
            s.pack(side="left", fill="x", expand=True, padx=10)
            self.man_sliders.append((s, val))
        bottom = ctk.CTkFrame(f, fg_color="transparent")
        bottom.pack(fill="x", padx=6, pady=(10, 8))
        self.link_cb = ctk.CTkSwitch(bottom, text="Link both fans", command=self.on_link,
                                     progress_color=ACCENT, font=("Segoe UI", 12))
        self.link_cb.pack(side="left")
        if self.settings["link_manual"]:
            self.link_cb.select()
        for label, rpm in (("Full", MAX_RPM), ("High", 4500), ("Medium", 3500), ("Quiet", 2000)):
            ui.ghost_button(bottom, label, lambda r=rpm: self.on_preset(r), width=64).pack(side="right", padx=(6, 0))
        self._refresh_manual_labels()

    def _show_panel(self, mode):
        for p in (self.p_bios, self.p_auto, self.p_manual, self.p_target):
            p.pack_forget()
        {MODE_BIOS: self.p_bios, MODE_AUTO: self.p_auto, MODE_MANUAL: self.p_manual,
         MODE_TARGET: self.p_target}[mode].pack(fill="both", expand=True)

    @staticmethod
    def _rpm_text(rpm):
        rpm = int(round(rpm / 100) * 100)
        return "Off" if rpm == 0 else f"{rpm:,} RPM"

    def on_mode(self, label):
        mode = LABEL_MODES[label]
        self.settings["mode"] = mode
        self._show_panel(mode)
        self.ctrl.send("mode", mode)
        save_settings(self.settings)
        self._update_tray_menu()

    def set_mode(self, mode):
        self.mode_btn.set(MODE_LABELS[mode])
        self.on_mode(MODE_LABELS[mode])

    def on_curve(self, i, rpm):
        key = self._editing
        self.settings[key][i][1] = int(rpm)
        self.ctrl.send(key, copy.deepcopy(self.settings[key]))
        self._refresh_presets()

    def on_curve_preset(self, name):
        """Apply a preset to both fan curves (the separate GPU curve too)."""
        for key in ("curve", "curve_gpu"):
            self.settings[key] = presets.points(name, CURVE_TEMPS)
            self.ctrl.send(key, copy.deepcopy(self.settings[key]))
        self.curve.set_points(self.settings[self._editing])
        save_settings(self.settings)
        self._refresh_presets()

    def _refresh_presets(self):
        """Highlight the preset that matches the current curve; 'custom' when none does."""
        cur = presets.current(self.settings["curve"], self.settings["curve_gpu"], self.settings["fans_linked"])
        for name, b in self.preset_btns.items():
            on = name == cur
            b.configure(fg_color=ACCENT if on else SURFACE_2, text_color=BG if on else TEXT)
        self.preset_lbl.configure(text="" if cur else "custom curve")

    def on_curve_reset(self):
        key = self._editing
        self.settings[key] = json.loads(json.dumps(DEFAULTS[key]))
        self.curve.set_points(self.settings[key])
        self.ctrl.send(key, copy.deepcopy(self.settings[key]))
        save_settings(self.settings)
        self._refresh_presets()

    def _sync_curve_which(self):
        linked = self.settings["fans_linked"]
        if linked:
            self.curve_which.pack_forget()
            self._editing = "curve"
        else:
            self.curve_which.pack(fill="x", padx=6, pady=(6, 0), before=self.curve)
            self._editing = "curve" if self.curve_which.get() == "CPU fan" else "curve_gpu"
        self.curve.set_points(self.settings[self._editing])

    def on_fans_linked(self):
        self.settings["fans_linked"] = not bool(self.sep_sw.get())
        self.ctrl.send("fans_linked", self.settings["fans_linked"])
        self._sync_curve_which()
        save_settings(self.settings)
        self._refresh_presets()

    def on_curve_which(self, label):
        self._sync_curve_which()

    def open_tuning(self):
        win = ctk.CTkToplevel(self)
        win.title("Fan tuning")
        win.geometry("420x420")
        win.configure(fg_color=BG)
        win.after(150, win.lift)
        card = ui.Card(win)
        card.pack(fill="both", expand=True, padx=14, pady=14)
        specs = [
            ("ctrl_tau", "Smoothing", "How long a temperature change must last before fans react.",
             0.5, 10.0, 19, lambda v: f"{v:.1f} s"),
            ("ramp_down", "Slow-down speed", "How quickly fans spin down once things cool off.",
             1, 4, 3, lambda v: f"{int(v) * 200} RPM/s"),
            ("hysteresis", "Hysteresis", "Temperature must drop this much before fans slow down.",
             0, 8, 8, lambda v: f"{v:.0f} °C"),
            ("ppt_lead_c", "Load anticipation", "Spin fans up early when CPU power jumps, before it heats up. 0 = off.",
             0, 10, 10, lambda v: "off" if int(v) == 0 else f"up to +{int(v)} °C"),
        ]
        for key, title, desc, lo, hi, steps, fmt in specs:
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=14, pady=(12, 0))
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")
            ctk.CTkLabel(top, text=title, font=("Segoe UI Semibold", 13), text_color=TEXT).pack(side="left")
            val = ctk.CTkLabel(top, text=fmt(self.settings[key]), font=("Segoe UI Semibold", 12), text_color=ACCENT)
            val.pack(side="right")
            ctk.CTkLabel(row, text=desc, font=("Segoe UI", 11), text_color=MUTED, anchor="w").pack(fill="x")

            def changed(v, key=key, val=val, fmt=fmt):
                v = round(v, 1) if key == "ctrl_tau" else int(round(v))
                self.settings[key] = v
                val.configure(text=fmt(v))
                self.ctrl.send("tuning", {key: v})
                self._schedule_save()
            s = ctk.CTkSlider(row, from_=lo, to=hi, number_of_steps=steps, command=changed,
                              progress_color=ACCENT, button_color=TEXT, fg_color=BORDER)
            s.set(self.settings[key])
            s.pack(fill="x", pady=(4, 0))

        def reset():
            keys = ("ctrl_tau", "ramp_down", "hysteresis", "ppt_lead_c")
            for key in keys:
                self.settings[key] = DEFAULTS[key]
            self.ctrl.send("tuning", {k: DEFAULTS[k] for k in keys})
            save_settings(self.settings)
            win.destroy()
            self.open_tuning()
        ui.ghost_button(card, "Defaults", reset, width=80).pack(anchor="e", padx=14, pady=12)

    def on_manual(self, i, v):
        rpm = int(round(v / 100) * 100)
        if self.settings["link_manual"]:
            self.settings["manual"] = [rpm, rpm]
            self.man_sliders[1 - i][0].set(rpm)
        else:
            self.settings["manual"][i] = rpm
        self._refresh_manual_labels()
        self.ctrl.send("manual", copy.deepcopy(self.settings["manual"]))
        self._schedule_save()

    def on_preset(self, rpm):
        self.settings["manual"] = [rpm, rpm]
        for s, _ in self.man_sliders:
            s.set(rpm)
        self._refresh_manual_labels()
        self.ctrl.send("manual", copy.deepcopy(self.settings["manual"]))
        save_settings(self.settings)

    def on_link(self):
        self.settings["link_manual"] = bool(self.link_cb.get())
        if self.settings["link_manual"]:
            self.on_manual(0, self.settings["manual"][0])
        save_settings(self.settings)

    def _refresh_manual_labels(self):
        for (s, lab), rpm in zip(self.man_sliders, self.settings["manual"]):
            lab.configure(text=self._rpm_text(rpm), text_color=RED if rpm == 0 else TEXT)

    def on_maxfan(self):
        self.ctrl.send("maxfan", bool(self.max_sw.get()))
