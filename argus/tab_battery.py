"""The Battery tab and the notice shown when a game starts on battery."""

import customtkinter as ctk
from argus import ui_widgets as ui
from argus.ui_widgets import BG, GREEN, MUTED, ORANGE, RED, SURFACE, SURFACE_2, TEXT, YELLOW


class BatteryWarning(ctk.CTkToplevel):
    """Always-on-top notice shown when a game starts on battery. Doesn't take focus."""
    W, H = 440, 172

    def __init__(self, master, game, limited=True):
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(fg_color=BG)
        sw = self.winfo_screenwidth()
        self.geometry(f"{self.W}x{self.H}+{(sw - self.W) // 2}+40")
        self.box = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=16, border_width=2,
                                border_color=ORANGE)
        self.box.pack(fill="both", expand=True)
        self.title_lbl = ctk.CTkLabel(self.box, text="🔋  You're about to game on battery",
                                      font=("Segoe UI Semibold", 16), text_color="#ffc58a")
        self.title_lbl.pack(anchor="w", padx=18, pady=(14, 4))
        limit = ("Game Mode is limited to save battery (no Performance mode, no max fans).\n"
                 if limited else "Performance will be lower and the battery will drain fast.\n")
        self.body = ctk.CTkLabel(self.box, justify="left", wraplength=self.W - 40, text_color=TEXT, text=(
            f"{game} is starting while unplugged. {limit}"
            "Connect the charger — full Game Mode switches on automatically."))
        self.body.pack(anchor="w", padx=18)
        ui.ghost_button(self.box, "Dismiss", self.destroy, width=80).pack(anchor="e", padx=16, pady=(8, 12))
        try:
            import winsound
            winsound.MessageBeep(0x30)  # MB_ICONEXCLAMATION
        except Exception:
            pass

    def charger_connected(self):
        self.box.configure(border_color=GREEN)
        self.title_lbl.configure(text="⚡  Charger connected — Game Mode on", text_color="#8ff0c4")
        self.body.configure(text="HP Performance mode, max fans, GPU curve and 144 Hz are applied. Have fun!")
        self.after(4000, self.destroy)


class BatteryTab:
    """Mixed into App."""

    # Battery tab ---------------------------------------------------------------
    def _build_battery_tab(self, tab):
        grid = ctk.CTkFrame(tab, fg_color="transparent")
        grid.pack(fill="x", padx=8, pady=10)
        self.bat_tiles = {}
        specs = [("charge", "Charge"), ("power", "Power"), ("time", "Time"),
                 ("health", "Battery health"), ("cycles", "Charge cycles"), ("capacity", "Capacity")]
        for i, (key, title) in enumerate(specs):
            c = ctk.CTkFrame(grid, fg_color=SURFACE_2, corner_radius=12)
            c.grid(row=i // 3, column=i % 3, padx=4, pady=4, sticky="nsew")
            grid.grid_columnconfigure(i % 3, weight=1, uniform="b")
            ctk.CTkLabel(c, text=title.upper(), font=("Segoe UI Semibold", 10), text_color=MUTED).pack(anchor="w", padx=12, pady=(8, 0))
            main = ctk.CTkLabel(c, text="—", font=("Segoe UI Semibold", 22), text_color=TEXT)
            main.pack(anchor="w", padx=12)
            sub = ctk.CTkLabel(c, text="", font=("Segoe UI", 11), text_color=MUTED)
            sub.pack(anchor="w", padx=12, pady=(0, 8))
            self.bat_tiles[key] = (main, sub)
        self.bat_tip = ctk.CTkLabel(tab, text="", font=("Segoe UI", 12), text_color=MUTED, wraplength=480, justify="left")
        self.bat_tip.pack(anchor="w", padx=16, pady=(4, 10))

    def _update_battery(self, b):
        mapped = bool(self.tabs["Battery"].winfo_ismapped())
        last = getattr(self, "_batt_seen", None)
        if last and last[0] is b and last[1] == mapped:
            return                       # same reading as last time (it only updates every ~3 s)
        self._batt_seen = (b, mapped)
        if not b:
            self.batt_chip.configure(text="")
            return
        pct = b.get("percent")
        if b["plugged"]:
            chip = f"  ⚡ {pct}%  " if pct is not None else "  ⚡  "
        else:
            chip = f"  🔋 {pct}% · {b['discharge_w']:.1f} W  " if pct is not None else "  🔋  "
        self.batt_chip.configure(text=chip, text_color=(YELLOW if (pct or 100) < 25 and not b["plugged"] else MUTED))
        if not self.tabs["Battery"].winfo_ismapped():
            return
        def hm(m):
            return "—" if m is None else (f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min")
        t = self.bat_tiles
        t["charge"][0].configure(text=f"{pct}%" if pct is not None else "—",
                                 text_color=GREEN if (pct or 0) >= 50 else (YELLOW if (pct or 0) >= 20 else RED))
        t["charge"][1].configure(text="charging" if b["charging"] else ("plugged in" if b["plugged"] else "on battery"))
        if b["plugged"]:
            t["power"][0].configure(text=f"{b['charge_w']:.1f} W" if b["charge_w"] else "—")
            t["power"][1].configure(text="charging rate" if b["charge_w"] else "not charging")
            t["time"][0].configure(text=hm(b.get("minutes_to_full")) if b.get("minutes_to_full") else "Full" if (pct or 0) >= 95 else "—")
            t["time"][1].configure(text="until full")
        else:
            t["power"][0].configure(text=f"{b['discharge_w']:.1f} W")
            t["power"][1].configure(text="being used now")
            t["time"][0].configure(text=hm(b.get("minutes_left")))
            t["time"][1].configure(text="left at this rate")
        h = b.get("health_pct")
        t["health"][0].configure(text=f"{h}%" if h is not None else "—",
                                 text_color=GREEN if (h or 0) >= 85 else (YELLOW if (h or 0) >= 70 else RED))
        t["health"][1].configure(text="of original capacity")
        t["cycles"][0].configure(text=str(b.get("cycles") if b.get("cycles") is not None else "—"))
        t["cycles"][1].configure(text="full charge cycles")
        t["capacity"][0].configure(text=f"{b.get('full_wh') or '—'} Wh")
        t["capacity"][1].configure(text=f"design {b.get('design_wh') or '—'} Wh")
        if not b["plugged"]:
            w = b["discharge_w"]
            tip = ("Light use — nice and efficient." if w < 8 else
                   "Moderate draw. Lower brightness or close background apps to stretch it." if w < 15 else
                   "High draw: something heavy is running (a game, the NVIDIA GPU, or a busy app).")
        else:
            tip = "Adaptive Battery Extender is on in the BIOS, so the charge is managed for battery longevity."
        self.bat_tip.configure(text=tip)

    _batt_popup = None
    _was_game_on_batt = False

    def _update_battery_warning(self, st):
        now = bool(st.get("game_on_battery"))
        popup = self._batt_popup if (self._batt_popup and self._batt_popup.winfo_exists()) else None
        if now and not self._was_game_on_batt and self.settings.get("battery_game_warning", True):
            if popup:
                popup.destroy()
            self._batt_popup = BatteryWarning(self, st.get("game") or "A game",
                                              limited=self.settings["battery_mode"])
        elif not now and self._was_game_on_batt and popup:
            if st.get("boosting") and st.get("on_battery") is False:
                popup.charger_connected()      # plugged in mid-launch
            else:
                popup.destroy()                # game closed
        self._was_game_on_batt = now
