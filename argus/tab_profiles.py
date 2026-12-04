"""The Profiles tab: per-game settings and suggestions from past sessions."""
import copy
import logging
import os

import customtkinter as ctk
from argus import game_profiles
from argus import history_views
from argus import profile_advisor
from argus import sessions
from argus import ui_widgets as ui
from argus.app_paths import SESSIONS_DIR
from argus.app_settings import save_settings
from argus.ui_widgets import ACCENT, BG, BORDER, MUTED, SURFACE_2, TEXT

log = logging.getLogger("argus")


class ProfilesTab:
    """Mixed into App."""

    # Profiles tab ---------------------------------------------------------------
    FAN_LABELS = {"target": "Hold temp", "auto": "Fan curve", "max": "Max"}
    CAP_CHOICES = [("No cap", 0)] + [(f"{m} MHz", m) for m in
                                     (5000, 4600, 4200, 4000, 3800, 3600, 3300, 3000, 2800, 2400, 2000)]

    def _build_profiles_tab(self, tab):
        from argus import gpu_curves
        box = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=4, pady=6)
        self._prof_key = None
        self._prof_loading = False
        ctk.CTkLabel(box, text="Game profiles", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(
            anchor="w", padx=10, pady=(4, 0))
        ctk.CTkLabel(box, text="Argus can profile a game for you: add it with + Running or Browse… and it starts "
                               "from a safe preset. While you play, Auto-protect lowers the CPU cap if temperatures "
                               "stay high. After 3 sessions of 5+ minutes, Suggest changes proposes adjustments "
                               "based on how your laptop performed. Games without a profile use the Game tab.",
                     font=("Segoe UI", 11), text_color=MUTED, wraplength=470, justify="left").pack(
            anchor="w", padx=10, pady=(0, 8))

        pick = ctk.CTkFrame(box, fg_color="transparent")
        pick.pack(fill="x", padx=10)
        self.prof_menu = ctk.CTkOptionMenu(pick, values=["…"], command=self.on_profile_pick, width=205, height=30,
                                           fg_color=SURFACE_2, button_color=BORDER, dropdown_fg_color=SURFACE_2)
        self.prof_menu.pack(side="left")
        ui.ghost_button(pick, "Delete", self.on_profile_delete, width=64).pack(side="right")
        ui.ghost_button(pick, "Browse…", self.on_profile_browse, width=76).pack(side="right", padx=(0, 6))
        self.prof_add_btn = ui.ghost_button(pick, "+ Running", self.on_profile_add_running, width=82)
        self.prof_add_btn.pack(side="right", padx=(0, 6))
        self.prof_status = ctk.CTkLabel(box, text="No game running", font=("Segoe UI", 11), text_color=MUTED,
                                        anchor="w", justify="left", wraplength=470)
        self.prof_status.pack(anchor="w", padx=10, pady=(6, 2))
        ui.ghost_button(box, "Suggest changes from my sessions", self.on_profile_suggest, width=230).pack(
            anchor="w", padx=10, pady=(2, 4))

        self.prof_editor = ctk.CTkFrame(box, fg_color=SURFACE_2, corner_radius=12)
        self.prof_editor.pack(fill="x", padx=8, pady=(4, 6))
        ed = self.prof_editor

        def row(title, desc=None):
            r = ctk.CTkFrame(ed, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=(10, 0))
            top = ctk.CTkFrame(r, fg_color="transparent")
            top.pack(fill="x")
            ctk.CTkLabel(top, text=title, font=("Segoe UI Semibold", 13), text_color=TEXT).pack(side="left")
            if desc:
                ctk.CTkLabel(r, text=desc, font=("Segoe UI", 11), text_color=MUTED, anchor="w", justify="left",
                             wraplength=430).pack(fill="x")
            return r, top

        r, top = row("Name")
        self.prof_name = ctk.CTkEntry(top, width=230, height=28, fg_color=BG, border_color=BORDER)
        self.prof_name.pack(side="right")
        self.prof_name.bind("<Return>", lambda e: self.on_profile_name())
        self.prof_name.bind("<FocusOut>", lambda e: self.on_profile_name())

        r, top = row("Fans", "Hold temp keeps the temperature steady and quiet; Max runs them flat out.")
        self.prof_fan = ui.segmented(top, list(self.FAN_LABELS.values()), self.on_profile_fan, height=28)
        self.prof_fan.pack(side="right")
        self.prof_target_row, top = row("Hold at")
        self.prof_target_val = ctk.CTkLabel(top, text="75 °C", font=("Segoe UI Semibold", 12), text_color=ACCENT)
        self.prof_target_val.pack(side="right")
        self.prof_target = ctk.CTkSlider(self.prof_target_row, from_=55, to=90, number_of_steps=35,
                                         command=self.on_profile_target, progress_color=ACCENT,
                                         button_color=TEXT, fg_color=BORDER)
        self.prof_target.pack(fill="x", pady=(4, 0))

        r, top = row("CPU speed cap", "Keeps CPU-heavy scenes from heating the shared cooling.")
        self.prof_cap = ctk.CTkOptionMenu(top, values=[c[0] for c in self.CAP_CHOICES], command=self.on_profile_cap,
                                          width=120, height=28, fg_color=BG, button_color=BORDER,
                                          dropdown_fg_color=SURFACE_2)
        self.prof_cap.pack(side="right")

        r, top = row("Full CPU boost", "Same, for this game only: Windows' Maximum processor state goes to 100% "
                                       "on AC power, then your own value comes back.")
        self.prof_max = ctk.CTkSwitch(top, text="", width=46, command=self.on_profile_max, progress_color=ACCENT,
                                      button_color=TEXT, fg_color=BORDER)
        self.prof_max.pack(side="right")

        self.prof_limit_row, top = row("Keep temperatures under")
        self.prof_limit_val = ctk.CTkLabel(top, text="87 °C", font=("Segoe UI Semibold", 12), text_color=ACCENT)
        self.prof_limit_val.pack(side="right")
        self.prof_limit = ctk.CTkSlider(self.prof_limit_row, from_=75, to=92, number_of_steps=17,
                                        command=self.on_profile_limit, progress_color=ACCENT,
                                        button_color=TEXT, fg_color=BORDER)
        self.prof_limit.pack(fill="x", pady=(4, 0))
        r, top = row("Auto-protect", "If the CPU or GPU stays above that limit, step the CPU cap down "
                                     "(never below the floor), then back up once it has cooled.")
        self.prof_gov = ctk.CTkSwitch(top, text="", width=46, command=self.on_profile_gov, progress_color=ACCENT,
                                      button_color=TEXT, fg_color=BORDER)
        self.prof_gov.pack(side="right")

        r, top = row("HP Performance mode", "Higher CPU/GPU power limits while the game runs.")
        self.prof_perf = ctk.CTkSwitch(top, text="", width=46, command=self.on_profile_perf, progress_color=ACCENT,
                                       button_color=TEXT, fg_color=BORDER)
        self.prof_perf.pack(side="right")

        r, top = row("GPU curve", "Applies an MSI Afterburner profile for this game." if self.features.afterburner
                     else "Needs MSI Afterburner, which was not found.")
        self.prof_ab = ctk.CTkSwitch(top, text="", width=46, command=self.on_profile_ab, progress_color=ACCENT,
                                     button_color=TEXT, fg_color=BORDER)
        self.prof_ab.pack(side="right")
        self._ab_slots = {f"{s} · {n}": s for s, n in gpu_curves.NAMES.items()}
        self.prof_ab_slot = ctk.CTkOptionMenu(top, values=list(self._ab_slots), command=self.on_profile_ab_slot,
                                              width=170, height=28, fg_color=BG, button_color=BORDER,
                                              dropdown_fg_color=SURFACE_2)
        self.prof_ab_slot.pack(side="right", padx=(0, 10))
        if not self.features.afterburner:
            self.prof_ab.configure(state="disabled")
            self.prof_ab_slot.configure(state="disabled")
        ctk.CTkFrame(ed, height=12, fg_color="transparent").pack()

        self._refresh_profile_menu()

    # -- profile data helpers --
    def _profiles(self):
        return self.settings.setdefault("game_profiles", {})

    def _profile_label(self, key):
        p = self._profiles().get(key, {})
        return f"{p.get('name') or key}  ·  {key}"

    def _refresh_profile_menu(self, select=None):
        profs = self._profiles()
        keys = sorted(profs, key=lambda k: (profs[k].get("name") or k).lower())
        self._prof_labels = {self._profile_label(k): k for k in keys}
        if select in profs:
            self._prof_key = select
        elif self._prof_key not in profs:
            self._prof_key = keys[0] if keys else None
        if keys:
            self.prof_menu.configure(values=list(self._prof_labels))
            self.prof_menu.set(self._profile_label(self._prof_key))
            self.prof_editor.pack(fill="x", padx=8, pady=(4, 6))
        else:
            self.prof_menu.configure(values=["(no profiles yet)"])
            self.prof_menu.set("(no profiles yet)")
            self.prof_editor.pack_forget()
        self._load_profile()

    def _load_profile(self):
        key = self._prof_key
        p = self._profiles().get(key)
        if not p:
            return
        self._prof_loading = True
        try:
            self.prof_name.delete(0, "end")
            self.prof_name.insert(0, p["name"])
            self.prof_fan.set(self.FAN_LABELS[p["fan"]])
            self.prof_target.set(p["target_c"])
            self.prof_target_val.configure(text=f"{p['target_c']} °C")
            if p["fan"] == "target":
                self.prof_target_row.pack(fill="x", padx=14, pady=(10, 0), after=self.prof_fan.master.master)
            else:
                self.prof_target_row.pack_forget()
            cap = next((lbl for lbl, mhz in self.CAP_CHOICES if mhz == p["cpu_cap_mhz"]), None)
            extra = [] if cap else [f"{p['cpu_cap_mhz']} MHz"]
            self.prof_cap.configure(values=[c[0] for c in self.CAP_CHOICES] + extra)   # only this profile's own
            self.prof_cap.set(cap or extra[0])
            (self.prof_max.select if p["cpu_max_pct"] else self.prof_max.deselect)()
            self.prof_limit.set(p["limit_c"])
            self.prof_limit_val.configure(text=f"{p['limit_c']} °C")
            (self.prof_gov.select if p["governor"] else self.prof_gov.deselect)()
            (self.prof_perf.select if p["perf"] else self.prof_perf.deselect)()
            (self.prof_ab.select if p["ab"] else self.prof_ab.deselect)()
            slot = next((k for k, v in self._ab_slots.items() if v == p["ab_profile"]), None)
            if slot:
                self.prof_ab_slot.set(slot)
        finally:
            self._prof_loading = False

    def _prof_set(self, **fields):
        """Change fields of the selected profile (validated), tell the controller, save."""
        key = self._prof_key
        if self._prof_loading or key not in self._profiles():
            return
        self._profiles()[key] = game_profiles.clean({**self._profiles()[key], **fields})
        self.ctrl.send("profiles", copy.deepcopy(self._profiles()))
        self._schedule_save()

    # -- handlers --
    def on_profile_pick(self, label):
        key = self._prof_labels.get(label)
        if key:
            self._prof_key = key
            self._load_profile()

    def on_profile_name(self):
        if self._prof_loading or not self._prof_key:
            return
        name = self.prof_name.get().strip()
        if name != self._profiles()[self._prof_key]["name"]:
            self._prof_set(name=name)
            self._refresh_profile_menu(select=self._prof_key)

    def on_profile_fan(self, label):
        fan = next(k for k, v in self.FAN_LABELS.items() if v == label)
        self._prof_set(fan=fan)
        self._load_profile()

    def on_profile_target(self, v):
        v = int(round(v))
        self.prof_target_val.configure(text=f"{v} °C")
        self._prof_set(target_c=v)

    def on_profile_cap(self, label):
        mhz = next((m for lbl, m in self.CAP_CHOICES if lbl == label), None)
        if mhz is None:                                      # a value outside the list, e.g. a suggested one
            number = label.split()[0]
            mhz = int(number) if number.isdigit() else None
        if mhz is not None:
            self._prof_set(cpu_cap_mhz=mhz)

    def on_profile_max(self):
        self._prof_set(cpu_max_pct=100 if self.prof_max.get() else 0)

    def on_profile_limit(self, v):
        v = int(round(v))
        self.prof_limit_val.configure(text=f"{v} °C")
        self._prof_set(limit_c=v)

    def on_profile_gov(self):
        self._prof_set(governor=bool(self.prof_gov.get()))

    def on_profile_perf(self):
        self._prof_set(perf=bool(self.prof_perf.get()))

    def on_profile_ab(self):
        self._prof_set(ab=bool(self.prof_ab.get()))

    def on_profile_ab_slot(self, label):
        self._prof_set(ab_profile=self._ab_slots[label])

    def _add_profile(self, exe, display):
        key = exe.strip().lower()
        if not key.endswith(".exe"):
            return
        if key not in self._profiles():
            self._profiles()[key] = game_profiles.new_profile(display, key, self.settings["game_afterburner"],
                                                             self.settings["afterburner_profile"])
            self.ctrl.send("profiles", copy.deepcopy(self._profiles()))
            save_settings(self.settings)
        self._refresh_profile_menu(select=key)

    def on_profile_add_running(self):
        game = self.ctrl.snapshot().get("game")
        if not game or not game.lower().endswith(".exe"):
            from tkinter import messagebox
            messagebox.showinfo("Game profile", "No game is running right now. Start the game first, or use Browse… "
                                                "to pick its .exe.")
            return
        self._add_profile(game, os.path.splitext(game)[0])

    def on_profile_browse(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(title="Choose the game's .exe", filetypes=[("Programs", "*.exe")])
        if not path:
            return
        exe = os.path.basename(path)
        if exe.lower() not in (e.lower() for e in self.settings["game_exes"]):
            self.settings["game_exes"].append(exe)                 # make sure it is detected as a game
            self.ctrl.send("game_exes", copy.deepcopy(self.settings["game_exes"]))
        self._add_profile(exe, os.path.splitext(exe)[0])

    def on_profile_suggest(self):
        key = self._prof_key
        prof = self._profiles().get(key)
        if not prof:
            return
        try:
            summaries = [sm for _, sm in sessions.list_sessions(SESSIONS_DIR)]
            mine = profile_advisor.sessions_for(key, prof["name"], summaries)
            sug, notes, used = profile_advisor.suggest(
                prof, mine, gpu_slot=self.settings["afterburner_profile"] if self.settings["game_afterburner"] else 0)
        except Exception:
            log.exception("profile suggestions failed")
            return

        def apply(field, value):
            profs = self._profiles()
            if key not in profs:
                return
            also = next((s.get("also", {}) for s in sug if s["field"] == field), {})
            profs[key] = game_profiles.clean({**profs[key], **also, field: value})
            log.info("profile %s: %s set to %s (suggestion accepted)", key, field, value)
            self.ctrl.send("profiles", copy.deepcopy(profs))
            self._schedule_save()
            if self._prof_key == key:
                self._load_profile()
        history_views.AdvisorWindow(self, prof["name"] or key, sug, notes, used, apply)

    def on_profile_delete(self):
        key = self._prof_key
        if not key or key not in self._profiles():
            return
        from tkinter import messagebox
        if messagebox.askyesno("Delete profile", f"Delete the profile for {self._profile_label(key)}?\n\n"
                                                 "The game will use the Game tab settings."):
            del self._profiles()[key]
            self.ctrl.send("profiles", copy.deepcopy(self._profiles()))
            save_settings(self.settings)
            self._refresh_profile_menu()

    def _update_profile_status(self, st):
        game, prof = st.get("game"), st.get("profile")
        if not game:
            text = "No game running"
        elif not st.get("boosting"):
            text = f"{game} detected - Game Boost is off"
        else:
            cap = st.get("cap_mhz")
            text = (f"Running: {prof or game}" + ("" if prof else "  (no profile - using the Game tab)")
                    + f"  ·  CPU cap {f'{cap} MHz' if cap else 'none'}"
                    + ("  ·  lowered to keep temperatures down" if st.get("gov_lowered") else ""))
        self._cfg(self.prof_status, text=text)
        self.prof_add_btn.configure(state="normal" if game else "disabled")
