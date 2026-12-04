"""The History tab and the session report window."""
import logging
import os
import subprocess

import customtkinter as ctk
from argus import history_views
from argus import sessions
from argus import ui_widgets as ui
from argus.app_paths import DATA_DIR, SESSIONS_DIR, _win_dir
from argus.app_settings import MAX_RPM
from argus.ui_widgets import (ACCENT, BG, BORDER, C_CPU, C_FAN, C_GPU, GREEN,
    MUTED, ORANGE, RED, SURFACE_2, TEXT, YELLOW)

log = logging.getLogger("argus")


def _dig(d, *keys, default=None):
    """d[k1][k2]... tolerant of missing keys / wrong types (a damaged session file)."""
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def _fmt_dur(sec):
    sec = int(sec or 0)
    h, m = divmod(sec // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min {sec % 60:02d} s"


class ReportWindow(ctk.CTkToplevel):
    """Post-game report: summary tiles, health checks, timeline and events."""

    def __init__(self, master, path):
        super().__init__(master)
        data = sessions.load(path)
        sm = data.get("summary") or {}
        self.title(f"Session report - {sm.get('game', '?')}")
        sh = self.winfo_screenheight()
        self.geometry(f"640x{min(860, sh - 90)}+60+10")
        self.configure(fg_color=BG)
        self.after(150, self.lift)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 8))
        ctk.CTkLabel(head, text=f"🎮  {sm.get('game', '?')}", font=("Segoe UI Semibold", 18), text_color=TEXT).pack(anchor="w")
        start = str(sm.get("start", "")).replace("T", "  ")
        ctk.CTkLabel(head, text=f"{start}   ·   {_fmt_dur(sm.get('duration_s'))}", font=("Segoe UI", 12),
                     text_color=MUTED).pack(anchor="w")

        tiles = ctk.CTkFrame(self, fg_color="transparent")
        tiles.pack(fill="x", padx=11)

        def tile(col, title, main, sub, color=TEXT):
            c = ui.Card(tiles)
            c.grid(row=0, column=col, padx=5, sticky="nsew")
            tiles.grid_columnconfigure(col, weight=1, uniform="t")
            ctk.CTkLabel(c, text=title.upper(), font=("Segoe UI Semibold", 10), text_color=MUTED).pack(anchor="w", padx=12, pady=(8, 0))
            ctk.CTkLabel(c, text=main, font=("Segoe UI Semibold", 22), text_color=color).pack(anchor="w", padx=12)
            ctk.CTkLabel(c, text=sub, font=("Segoe UI", 11), text_color=MUTED).pack(anchor="w", padx=12, pady=(0, 8))

        def v(x, unit="", nd=0):
            return "—" if x is None else f"{x:.{nd}f}{unit}"

        tile(0, "CPU peak", v(_dig(sm, "cpu", "max"), "°"),
             f"avg {v(_dig(sm, 'cpu', 'avg'), '°')} · {v(_dig(sm, 'cpu_w', 'avg'), ' W')}",
             ui.heat_color(_dig(sm, "cpu", "max")))
        tile(1, "GPU peak", v(_dig(sm, "gpu", "max"), "°"),
             f"avg {v(_dig(sm, 'gpu', 'avg'), '°')} · {v(_dig(sm, 'gpu_w', 'avg'), ' W')}",
             ui.heat_color(_dig(sm, "gpu", "max")))
        tile(2, "Fans avg", v(_dig(sm, "fan1", "avg")), f"RPM · max {v(_dig(sm, 'fan1', 'max'))}")
        tile(3, "Game Boost", f"{_dig(sm, 'pct', 'boost', default=0)}%", f"Performance {_dig(sm, 'pct', 'perf', default=0)}%")

        clocks = sessions.clock_summary(sm)
        if clocks:                                     # sessions recorded before clocks were kept have none
            ctk.CTkLabel(self, text=clocks, font=("Segoe UI", 11), text_color=MUTED, anchor="w", justify="left",
                         wraplength=600).pack(fill="x", padx=18, pady=(8, 0))

        chart_card = ui.Card(self)
        chart_card.pack(fill="x", padx=16, pady=(10, 0))
        legend = ctk.CTkFrame(chart_card, fg_color="transparent")
        legend.pack(fill="x", padx=14, pady=(8, 0))
        ctk.CTkLabel(legend, text="TIMELINE", font=("Segoe UI Semibold", 11), text_color=MUTED).pack(side="left")
        for text, col in (("Fan", C_FAN), ("GPU", C_GPU), ("CPU", C_CPU)):
            ctk.CTkLabel(legend, text=f"●  {text}", text_color=col, font=("Segoe UI Semibold", 11)).pack(side="right", padx=(10, 0))
        ui.SessionChart(chart_card, data, MAX_RPM, height=160).pack(fill="x", padx=6, pady=(0, 8))

        checks = ui.Card(self)
        checks.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(checks, text="HEALTH CHECKS", font=("Segoe UI Semibold", 11), text_color=MUTED).pack(anchor="w", padx=14, pady=(10, 4))
        pct = sm.get("pct") if isinstance(sm.get("pct"), dict) else {}
        rows = [
            ("CPU at its 100 °C limit", pct.get("cpu_limit", 0), 10, "%"),
            ("GPU at or above 87 °C", pct.get("gpu_hot", 0), 10, "%"),
            ("GPU slowed by heat / power brake", pct.get("gpu_throttle", 0), 5, "%"),
            ("Fan-control dropouts (auto-fixed)", sm.get("dropouts", 0), 1, ""),
            ("Alerts", sm.get("alerts", 0), 1, ""),
            ("Played on battery", pct.get("battery", 0), 1, "%"),
        ]
        for label, val, warn_at, unit in rows:
            r = ctk.CTkFrame(checks, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=0)
            ok = val < warn_at
            ctk.CTkLabel(r, text=("✓" if ok else "!"), width=18, font=("Segoe UI Semibold", 13),
                         text_color=GREEN if ok else ORANGE).pack(side="left")
            ctk.CTkLabel(r, text=label, font=("Segoe UI", 12), text_color=TEXT).pack(side="left", padx=(6, 0))
            ctk.CTkLabel(r, text=f"{val}% of the time" if unit == "%" else str(val), font=("Segoe UI Semibold", 12),
                         text_color=TEXT if ok else ORANGE).pack(side="right")
        ctk.CTkFrame(checks, height=8, fg_color="transparent").pack()

        evs = [e for e in data.get("events", []) if isinstance(e, dict) and e.get("kind") not in ("start", "end")]
        ev_card = ui.Card(self)
        ev_card.pack(fill="both", expand=True, padx=16, pady=(10, 14))
        ctk.CTkLabel(ev_card, text="EVENTS", font=("Segoe UI Semibold", 11), text_color=MUTED).pack(anchor="w", padx=14, pady=(10, 2))
        box = ctk.CTkScrollableFrame(ev_card, fg_color="transparent", height=90)
        box.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        if not evs:
            ctk.CTkLabel(box, text="Nothing unusual happened.", text_color=MUTED, font=("Segoe UI", 12)).pack(anchor="w", padx=6)
        colors = {"alert": RED, "dropout": ORANGE, "power": YELLOW, "boost": ACCENT}
        for e in evs:
            m, s_ = divmod(int(e.get("t") or 0), 60)
            ctk.CTkLabel(box, text=f"{m:02d}:{s_:02d}   {e.get('text', '')}", anchor="w", justify="left", wraplength=560,
                         font=("Segoe UI", 12), text_color=colors.get(e.get("kind"), TEXT)).pack(anchor="w", padx=6)


class HistoryTab:
    """Mixed into App."""

    # History tab --------------------------------------------------------------
    def _build_history_tab(self, tab):
        top = ctk.CTkFrame(tab, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(top, text="Game sessions", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(side="left")
        ui.ghost_button(top, "Open folder", lambda: self._open_path(SESSIONS_DIR) if os.path.isdir(SESSIONS_DIR) else None,
                        width=96).pack(side="right")
        self.cmp_btn = ui.ghost_button(top, "Compare", self.open_compare, width=82)
        self.cmp_btn.pack(side="right", padx=(0, 6))
        ui.ghost_button(top, "Trends", self.open_trends, width=70).pack(side="right", padx=(0, 6))
        self.hist_hint = ctk.CTkLabel(tab, text="Tick two sessions to compare them.", font=("Segoe UI", 11),
                                      text_color=MUTED, anchor="w")
        self.hist_hint.pack(fill="x", padx=16)
        self._hist_sel = []
        self.hist_box = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        self.hist_box.pack(fill="both", expand=True, padx=8, pady=(0, 10))

    def _refresh_history(self):
        for w in self.hist_box.winfo_children():
            w.destroy()
        items = sessions.list_sessions(SESSIONS_DIR)
        if not items:
            ctk.CTkLabel(self.hist_box, text="No game sessions yet. Play a game and its report appears here.",
                         text_color=MUTED, font=("Segoe UI", 12)).pack(anchor="w", padx=6, pady=10)
            return
        self._hist_items = dict(items)
        self._hist_sel = [p for p in self._hist_sel if p in self._hist_items]
        for path, sm in items:
            row = ctk.CTkFrame(self.hist_box, fg_color=SURFACE_2, corner_radius=10, cursor="hand2")
            row.pack(fill="x", pady=3, padx=2)
            pick = ctk.CTkCheckBox(row, text="", width=22, checkbox_width=18, checkbox_height=18,
                                   fg_color=ACCENT, border_color=BORDER, hover_color=ACCENT,
                                   command=lambda p=path: self._toggle_hist(p))
            if path in self._hist_sel:
                pick.select()
            pick.pack(side="left", padx=(10, 0))
            ui.ghost_button(row, "CSV", lambda p=path: self._export_session(p), width=44).pack(side="right",
                                                                                              padx=(0, 10))
            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", padx=12, pady=8)
            ctk.CTkLabel(left, text=sm.get("game", "?"), font=("Segoe UI Semibold", 13), text_color=TEXT, height=18).pack(anchor="w")
            ctk.CTkLabel(left, text=f"{str(sm.get('start', '')).replace('T', '  ')[:-3]}  ·  {_fmt_dur(sm.get('duration_s'))}",
                         font=("Segoe UI", 11), text_color=MUTED, height=16).pack(anchor="w")
            right = ctk.CTkFrame(row, fg_color="transparent")
            right.pack(side="right", padx=12)
            cmax, gmax = _dig(sm, "cpu", "max"), _dig(sm, "gpu", "max")
            ctk.CTkLabel(right, text=f"CPU {cmax:.0f}°" if cmax is not None else "CPU —", text_color=ui.heat_color(cmax),
                         font=("Segoe UI Semibold", 12)).pack(side="left", padx=6)
            ctk.CTkLabel(right, text=f"GPU {gmax:.0f}°" if gmax is not None else "GPU —", text_color=ui.heat_color(gmax),
                         font=("Segoe UI Semibold", 12)).pack(side="left", padx=6)
            if sm.get("alerts"):
                ctk.CTkLabel(right, text=f"{sm['alerts']} alert{'s' if sm['alerts'] > 1 else ''}", text_color=RED,
                             font=("Segoe UI Semibold", 11)).pack(side="left", padx=4)
            if sm.get("dropouts"):
                ctk.CTkLabel(right, text=f"{sm['dropouts']} fan dropout", text_color=ORANGE,
                             font=("Segoe UI Semibold", 11)).pack(side="left", padx=4)
            for w in [row, left, right] + list(left.winfo_children()) + list(right.winfo_children()):
                w.bind("<Button-1>", lambda e, p=path: self.open_report(p))

    def _toggle_hist(self, path):
        if path in self._hist_sel:
            self._hist_sel.remove(path)
        else:
            self._hist_sel.append(path)
            if len(self._hist_sel) > 2:              # keep the two most recent picks
                self._hist_sel.pop(0)
                self._refresh_history()
        n = len(self._hist_sel)
        self.hist_hint.configure(text="Ready: press Compare." if n == 2 else
                                 "Tick one more session to compare." if n == 1 else
                                 "Tick two sessions to compare them.")

    def open_compare(self):
        if len(self._hist_sel) != 2:
            self.hist_hint.configure(text="Tick exactly two sessions first, then press Compare.", text_color=ORANGE)
            return
        try:
            a, b = ((p, self._hist_items[p]) for p in self._hist_sel)
            history_views.CompareWindow(self, a, b)
        except Exception:
            log.exception("compare failed")

    def open_trends(self):
        try:
            history_views.TrendWindow(self, sessions.list_sessions(SESSIONS_DIR))
        except Exception:
            log.exception("trends failed")

    def _export_session(self, path):
        try:
            out = sessions.export_csv(path, os.path.join(DATA_DIR, "exports"))
            subprocess.Popen([os.path.join(_win_dir("GetWindowsDirectoryW", r"C:\Windows"), "explorer.exe"),
                              "/select,", out])
        except Exception:
            log.exception("export failed")
            self._notify("Export failed", os.path.basename(path))

    def open_report(self, path):
        try:
            ReportWindow(self, path)
        except Exception:
            log.exception("report failed")
