"""The Game tab: Game Boost settings, game folders and the in-game overlay."""
import copy
import os

import customtkinter as ctk
from argus import game_folders
from argus import ui_widgets as ui
from argus.app_settings import save_settings
from argus.overlay import CORNERS
from argus.ui_widgets import BORDER, MUTED, ORANGE, SURFACE_2, TEXT


class GameTab:
    """Mixed into App."""

    def on_overlay_cb(self):
        self.settings["overlay_enabled"] = bool(self.overlay_cb.get())
        save_settings(self.settings)

    def on_overlay_corner(self, corner):
        self.settings["overlay_corner"] = corner
        self.overlay.set_corner(corner)
        save_settings(self.settings)

    def _update_overlay(self, st):
        game = st.get("game")
        if not (self.settings.get("overlay_enabled") and game):
            self.overlay.hide()
            return
        self.overlay.update_values(st.get("fps"), st.get("cpu"), st.get("gpu"), st.get("cpu_mhz"), st.get("gpu_mhz"))
        self.overlay.show()

    # Game Boost tab -----------------------------------------------------------
    def _build_game_tab(self, tab):
        hero = ctk.CTkFrame(tab, fg_color=SURFACE_2, corner_radius=12)
        hero.pack(fill="x", padx=12, pady=(12, 6))
        hero.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(hero, text="🎮  Game Boost", font=("Segoe UI Semibold", 16),
                     text_color=TEXT).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 0))
        self.game_status = ctk.CTkLabel(hero, text="No game running", text_color=MUTED,
                                        font=("Segoe UI", 12), anchor="w")
        self.game_status.grid(row=1, column=0, sticky="w", padx=14, pady=(0, 12))
        self.game_sw = ctk.CTkSwitch(hero, text="", width=46, command=self.on_game_boost,
                                     progress_color=ORANGE, button_color=TEXT, fg_color=BORDER)
        self.game_sw.grid(row=0, column=1, rowspan=2, padx=14)
        if self.settings["game_boost"]:
            self.game_sw.select()

        body = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        fanrow = ctk.CTkFrame(body, fg_color="transparent")
        fanrow.pack(fill="x", pady=(2, 6))
        ctk.CTkLabel(fanrow, text="Fans while gaming", font=("Segoe UI Semibold", 13),
                     text_color=TEXT).pack(side="left")
        self.game_fan_btn = ui.segmented(fanrow, ["Max", "Auto curve"], self.on_game_fan, height=28)
        self.game_fan_btn.pack(side="right")
        self.game_fan_btn.set("Max" if self.settings["game_fan"] == "max" else "Auto curve")

        rows = [
            ("game_perf_cb", "HP Performance mode", "Higher CPU/GPU power limits.",
             self.settings["game_perf"], self.on_game_perf, None),
            ("game_ab_cb", "Apply GPU curve",
             "The curve chosen in the GPU tab; Afterburner closes after the game."
             if self.features.afterburner else "Needs MSI Afterburner, which was not found.",
             self.settings["game_afterburner"], self.on_game_ab, None),
            ("game_cap_cb", ui.cap_label(self._cap_on_mhz),
             f"Starts at {self._cap_on_mhz / 1000:.1f} GHz; the thermal governor lowers it only if CPU or GPU stays hot.",
             self.settings["game_cpu_cap_mhz"] > 0, self.on_game_cap, None),
            ("game_max_cb", "Full CPU boost in games",
             "While a game runs on AC power, Windows' Maximum processor state goes to 100% so the CPU can boost. "
             "Your own value is put back afterwards.",
             self.settings["game_cpu_max_pct"] > 0, self.on_game_max, None),
            ("game_fs_cb", "Treat any full-screen app as a game", "Steam, EA, Epic, Ubisoft, Riot and Xbox games are found automatically.",
             self.settings["game_fullscreen"], self.on_game_fs,
             lambda m: ui.ghost_button(m, "Add game…", self.on_add_game, width=86)),
            ("game_dirs_cb", "Your game folders",
             "Argus no longer searches a default games folder. If your games are in one, add it here."
             if self.settings["folders_notice"] else "Games kept somewhere else? Choose the folder and Argus finds them.",
             None, None, lambda m: ui.ghost_button(m, "Folders…", self.on_game_folders, width=86)),
            ("overlay_cb", "In-game overlay", "FPS, temperatures and clock in a corner (not exclusive full screen)."
             if self.features.presentmon else "Temperatures and clock in a corner. FPS needs PresentMon.",
             self.settings["overlay_enabled"], self.on_overlay_cb,
             lambda m: ctk.CTkOptionMenu(m, values=list(CORNERS), width=110, height=26,
                                         command=self.on_overlay_corner, fg_color=SURFACE_2,
                                         button_color=BORDER, dropdown_fg_color=SURFACE_2,
                                         variable=ctk.StringVar(value=self.settings["overlay_corner"]))),
        ]
        for i, (attr, title, desc, val, cmd, extra) in enumerate(rows):
            if i:
                ui.divider(body).pack(fill="x", pady=6)
            row = ui.SettingRow(body, title, desc, val, cmd, extra=extra)
            row.pack(fill="x")
            setattr(self, attr, row)
        if not self.features.afterburner:
            self.game_ab_cb.switch.configure(state="disabled")

    # ---- handlers ---------------------------------------------------------
    def on_game_boost(self):
        self.settings["game_boost"] = bool(self.game_sw.get())
        self.ctrl.send("game_boost", self.settings["game_boost"])
        save_settings(self.settings)

    def on_game_fan(self, label):
        self.settings["game_fan"] = "max" if label == "Max" else "auto"
        self.ctrl.send("game_fan", self.settings["game_fan"])
        save_settings(self.settings)

    def on_game_perf(self):
        self.settings["game_perf"] = bool(self.game_perf_cb.get())
        self.ctrl.send("game_perf", self.settings["game_perf"])
        save_settings(self.settings)

    def on_game_cap(self):
        self.settings["game_cpu_cap_mhz"] = self._cap_on_mhz if self.game_cap_cb.get() else 0
        self.ctrl.send("game_cpu_cap", self.settings["game_cpu_cap_mhz"])
        save_settings(self.settings)

    def on_game_max(self):
        self.settings["game_cpu_max_pct"] = 100 if self.game_max_cb.get() else 0
        self.ctrl.send("game_cpu_max_pct", self.settings["game_cpu_max_pct"])
        save_settings(self.settings)

    def on_game_ab(self):
        self.settings["game_afterburner"] = bool(self.game_ab_cb.get())
        self.ctrl.send("game_afterburner", self.settings["game_afterburner"])
        save_settings(self.settings)

    def on_game_fs(self):
        self.settings["game_fullscreen"] = bool(self.game_fs_cb.get())
        self.ctrl.send("game_fullscreen", self.settings["game_fullscreen"])
        save_settings(self.settings)

    def on_game_folders(self):
        if self.settings["folders_notice"]:
            self.settings["folders_notice"] = False
            save_settings(self.settings)
        win = getattr(self, "_folders_win", None)
        if win is not None and win.winfo_exists():       # a second window would save over the first one's list
            win.lift()
            win.focus_force()
            return
        self._folders_win = game_folders.GameFoldersWindow(self, self.settings["game_dirs"], self._set_game_dirs,
                                                           self._add_profile)

    def _set_game_dirs(self, dirs):
        self.settings["game_dirs"] = list(dirs)
        self.ctrl.send("game_dirs", list(dirs))
        save_settings(self.settings)

    def on_add_game(self):
        from tkinter import filedialog, messagebox
        path = filedialog.askopenfilename(title="Choose a game's .exe", filetypes=[("Programs", "*.exe")])
        if not path:
            return
        exe = os.path.basename(path)
        if exe.lower() not in (e.lower() for e in self.settings["game_exes"]):
            self.settings["game_exes"].append(exe)
            self.ctrl.send("game_exes", copy.deepcopy(self.settings["game_exes"]))
            save_settings(self.settings)
        messagebox.showinfo("Game Boost", f"{exe} will now trigger Game Boost.\n\n"
                            "Games from the common launchers and your game folders are detected automatically.")
