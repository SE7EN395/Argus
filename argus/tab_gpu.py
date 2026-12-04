"""The GPU tab: Afterburner curves and the GPU test."""
import logging
import threading
import time

import customtkinter as ctk
from argus import ui_widgets as ui
from argus.app_settings import save_settings
from argus.ui_widgets import ACCENT, BORDER, GREEN, MUTED, ORANGE, RED, SURFACE_2, TEXT

log = logging.getLogger("argus")


class GpuTab:
    """Mixed into App."""

    # GPU tab ------------------------------------------------------------------
    def _build_gpu_tab(self, tab):
        from argus import gpu_curves
        self._gc = gpu_curves
        box = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=4, pady=6)
        if not gpu_curves.available():
            ctk.CTkLabel(box, text="MSI Afterburner isn't installed, so GPU curves can't be managed.",
                         text_color=MUTED).pack(anchor="w", padx=10, pady=10)
            return
        ctk.CTkLabel(box, text="Curve used in games", font=("Segoe UI Semibold", 14), text_color=TEXT).pack(anchor="w", padx=10, pady=(6, 2))
        ctk.CTkLabel(box, text="Game Boost applies this Afterburner profile when a game starts.",
                     font=("Segoe UI", 11), text_color=MUTED).pack(anchor="w", padx=10)
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(6, 4))
        self.gpu_profile_menu = ctk.CTkOptionMenu(row, values=["…"], command=self.on_gpu_profile, width=330, height=30,
                                                  fg_color=SURFACE_2, button_color=BORDER, dropdown_fg_color=SURFACE_2)
        self.gpu_profile_menu.pack(side="left")
        ui.ghost_button(row, "Apply now", self.on_gpu_apply_now, width=86).pack(side="right")
        ui.divider(box).pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(box, text="Make a custom curve", font=("Segoe UI Semibold", 14), text_color=TEXT).pack(anchor="w", padx=10)
        if gpu_curves.custom_supported():
            self._build_custom_curve(box)
        else:
            ctk.CTkLabel(box, text=gpu_curves.UNTESTED_TEXT, font=("Segoe UI", 11), text_color=MUTED,
                         wraplength=470, justify="left").pack(anchor="w", padx=10)
        ui.divider(box).pack(fill="x", padx=10, pady=10)

        ctk.CTkLabel(box, text="Stability & performance test", font=("Segoe UI Semibold", 14), text_color=TEXT).pack(anchor="w", padx=10)
        ctk.CTkLabel(box, text="Runs the selected curve under full GPU load for 60 s (fans max, Performance mode) "
                               "and checks for calculation errors. Takes ~1.5 min; don't game meanwhile.",
                     font=("Segoe UI", 11), text_color=MUTED, wraplength=470, justify="left").pack(anchor="w", padx=10)
        r3 = ctk.CTkFrame(box, fg_color="transparent")
        r3.pack(fill="x", padx=10, pady=(8, 4))
        self.gc_test_btn = ctk.CTkButton(r3, text="Test selected curve", command=self.on_gpu_test, height=30,
                                         fg_color=ACCENT, hover_color="#4b7cf0", font=("Segoe UI Semibold", 12))
        self.gc_test_btn.pack(side="left")
        self.gc_status = ctk.CTkLabel(r3, text="", text_color=MUTED, font=("Segoe UI", 11))
        self.gc_status.pack(side="left", padx=10)
        self.gc_results = ctk.CTkFrame(box, fg_color="transparent")
        self.gc_results.pack(fill="x", padx=10)
        self._gpu_results = []
        self._refresh_gpu_profiles()

    def _build_custom_curve(self, box):
        ctk.CTkLabel(box, text="Shifts the stock curve up and caps voltage (undervolt). Saved as Profile 5 'Custom'.",
                     font=("Segoe UI", 11), text_color=MUTED, wraplength=470, justify="left").pack(anchor="w", padx=10)
        r1 = ctk.CTkFrame(box, fg_color="transparent")
        r1.pack(fill="x", padx=10, pady=(8, 0))
        ctk.CTkLabel(r1, text="Clock offset", width=90, anchor="w", text_color=TEXT).pack(side="left")
        self.gc_off_lbl = ctk.CTkLabel(r1, text="+0 MHz", width=80, anchor="e", font=("Segoe UI Semibold", 12), text_color=ACCENT)
        self.gc_off_lbl.pack(side="right")
        self.gc_off = ctk.CTkSlider(r1, from_=0, to=500, number_of_steps=20, progress_color=ACCENT, button_color=TEXT,
                                    fg_color=BORDER, command=lambda v: self.gc_off_lbl.configure(text=f"+{int(v)} MHz"))
        self.gc_off.set(0)
        self.gc_off.pack(side="left", fill="x", expand=True, padx=8)
        r2 = ctk.CTkFrame(box, fg_color="transparent")
        r2.pack(fill="x", padx=10, pady=(8, 0))
        ctk.CTkLabel(r2, text="Voltage cap", width=90, anchor="w", text_color=TEXT).pack(side="left")
        self.gc_cap = ui.segmented(r2, ["900 mV", "925 mV", "950 mV"], lambda v: None, height=26)
        self.gc_cap.set("925 mV")
        self.gc_cap.pack(side="left", padx=8)
        ui.ghost_button(r2, "Save as Custom", self.on_gpu_build, width=110).pack(side="right")

    def _refresh_gpu_profiles(self):
        try:
            profs = self._gc.list_profiles()
        except Exception:
            log.exception("list profiles failed")
            profs = []
        self._gpu_profiles = {f"{slot} · {name} · {s['peak_mhz']} MHz @ {s['peak_at_mv']} mV": slot
                              for slot, name, s in profs}
        labels = list(self._gpu_profiles) or ["(no curves found)"]
        self.gpu_profile_menu.configure(values=labels)
        cur = next((k for k, v in self._gpu_profiles.items() if v == self.settings["afterburner_profile"]), labels[0])
        self.gpu_profile_menu.set(cur)

    def on_gpu_profile(self, label):
        slot = self._gpu_profiles.get(label)
        if slot:
            self.settings["afterburner_profile"] = slot
            self.ctrl.send("ab_profile", slot)
            save_settings(self.settings)

    def _bg(self, fn, done=None):
        def run():
            try:
                res = fn()
            except Exception as e:
                log.exception("background task failed")
                res = e
            if done:
                self.ui_queue.put(lambda: done(res))
        threading.Thread(target=run, daemon=True).start()

    def on_gpu_apply_now(self):
        slot = self.settings["afterburner_profile"]
        self.gc_status.configure(text=f"Applying profile {slot}…", text_color=MUTED)
        game = bool(self.ctrl.snapshot().get("game"))

        def done(r):
            if isinstance(r, Exception):
                self.gc_status.configure(text=f"Failed: {r}", text_color=RED)
            elif r is False:
                self.gc_status.configure(text="Not applied: a game is running. Game Boost applies the profile itself.",
                                         text_color=ORANGE)
            else:
                self.gc_status.configure(text=f"Profile {slot} applied.", text_color=GREEN)
        self._bg(lambda: self._gc.apply_profile(slot, game_running=game), done)

    def on_gpu_build(self):
        off, cap = int(self.gc_off.get()), int(self.gc_cap.get().split()[0])
        def done(r):
            if isinstance(r, Exception):
                self.gc_status.configure(text=f"Couldn't save: {r}", text_color=RED)
                return
            self._refresh_gpu_profiles()
            label = next(k for k, v in self._gpu_profiles.items() if v == self._gc.CUSTOM_SLOT)
            self.gpu_profile_menu.set(label)
            self.gc_status.configure(text=f"Saved Custom: +{off} MHz, cap {cap} mV → {r['peak_mhz']} MHz. "
                                          "Selected for games; test it next.", text_color=GREEN)
            self.on_gpu_profile(label)
        base = self.settings["afterburner_base"]
        self._bg(lambda: self._gc.build_custom(off, cap, base), done)

    def on_gpu_test(self):
        st = self.ctrl.snapshot()
        if st.get("game"):
            self.gc_status.configure(text="Close the game first.", text_color=ORANGE)
            return
        slot = self.settings["afterburner_profile"]
        label = self.gpu_profile_menu.get().split(" · ")[1] if " · " in self.gpu_profile_menu.get() else f"Profile {slot}"
        self.gc_test_btn.configure(state="disabled")
        self.gc_status.configure(text="Preparing: fans max, Performance mode, applying curve…", text_color=MUTED)

        def work():
            self.ctrl.send("bench", True)
            try:
                time.sleep(4)
                self._gc.apply_profile(slot)
                prog = lambda t: self.ui_queue.put(lambda: self.gc_status.configure(text=t, text_color=MUTED))
                return self._gc.benchmark(label, 60, progress=prog)
            finally:
                self.ctrl.send("bench", False)

        def done(r):
            self.gc_test_btn.configure(state="normal")
            if isinstance(r, Exception) or not isinstance(r, dict):
                self.gc_status.configure(text=f"Test failed: {r}", text_color=RED)
                return
            self._gpu_results.insert(0, r)
            ok = r.get("stable")
            self.gc_status.configure(text="Stable ✓" if ok else "UNSTABLE ✗ — use a lower offset", text_color=GREEN if ok else RED)
            for w in self.gc_results.winfo_children():
                w.destroy()
            for res in self._gpu_results[:6]:
                line = ctk.CTkFrame(self.gc_results, fg_color=SURFACE_2, corner_radius=8)
                line.pack(fill="x", pady=2)
                good = res.get("stable")
                txt = (f"{res.get('label')}:  {res.get('tflops_sustained', 0) or 0:.2f} TFLOPS · "
                       f"{res.get('heavy_avg_mhz', 0) or 0:.0f} MHz · {res.get('heavy_avg_w', 0) or 0:.0f} W · "
                       f"{res.get('heavy_max_t', '—')} °C")
                ctk.CTkLabel(line, text=("✓  " if good else "✗  ") + txt, anchor="w",
                             text_color=GREEN if good else RED, font=("Segoe UI", 12)).pack(fill="x", padx=10, pady=4)
        self._bg(work, done)
