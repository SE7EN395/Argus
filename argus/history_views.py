"""History extras: per-game trends across sessions, and a side-by-side comparison of two sessions.

Kept out of argus.pyw so it can be imported (and tested) without the app's admin/single-instance start-up.
"""
import customtkinter as ctk
from PIL import ImageDraw

from argus import sessions
from argus import ui_widgets as ui
from argus.ui_widgets import (BG, BORDER, C_CPU, C_GPU, DIM, GREEN, MUTED, RED, SURFACE_2, TEXT, VIOLET, font,
                        hex_rgb)


class TrendChart(ui.PilCanvas):
    """Peak CPU and GPU temperature per session (left axis), FPS average as dots on the right scale."""
    LO, HI = 30, 100

    def __init__(self, master, sms, height=150):
        super().__init__(master, height=height)
        self.sms = sms

    def draw(self, img, w, h, s):
        paint(img, w, h, s, self.sms, self.LO, self.HI)


def paint(img, w, h, s, sms, lo=30, hi=100):
    """The trend picture (also used directly by the tests)."""
    d = ImageDraw.Draw(img)
    left, right, top, bot = 36 * s, w - 40 * s, 10 * s, h - 22 * s
    n = len(sms)

    def X(i):
        return (left + right) / 2 if n == 1 else left + (right - left) * i / (n - 1)

    def Y(v):
        v = max(lo, min(hi, v))
        return bot - (v - lo) / (hi - lo) * (bot - top)

    for g in (40, 60, 80, 100):
        d.line([(left, Y(g)), (right, Y(g))], fill=hex_rgb(BORDER), width=1 * s)
        d.text((6 * s, Y(g) - 7 * s), f"{g}°", font=font(10 * s), fill=DIM)
    step = max(1, n // 6)
    for i in range(0, n, step):
        st = sms[i].get("start") or ""
        label = f"{st[8:10]}/{st[5:7]} {st[11:16]}" if len(st) >= 16 else st
        lw = d.textlength(label, font=font(10 * s))
        x = min(max(X(i) - lw / 2, left - 30 * s), w - lw - 2 * s)
        d.text((x, bot + 5 * s), label, font=font(10 * s), fill=DIM)

    fps = [sessions.stat(x, "fps", "avg") for x in sms]
    fmax = max([v for v in fps if v is not None] or [0])
    if fmax:
        top_fps = max(60, int((fmax + 29) // 30 * 30))
        d.text((right + 6 * s, top - 2 * s), f"{top_fps}", font=font(10 * s), fill=hex_rgb(VIOLET))
        d.text((right + 6 * s, bot - 12 * s), "FPS", font=font(10 * s), fill=hex_rgb(VIOLET))
        for i, v in enumerate(fps):
            if v is not None:
                y = bot - v / top_fps * (bot - top)
                r = 4 * s
                d.rectangle((X(i) - r, y - r, X(i) + r, y + r), fill=hex_rgb(VIOLET, 210))

    for key, col in (("gpu", C_GPU), ("cpu", C_CPU)):
        pts = [(X(i), Y(v)) for i, x in enumerate(sms) if (v := sessions.stat(x, key, "max")) is not None]
        if len(pts) > 1:
            d.line(pts, fill=hex_rgb(col), width=2 * s + 1, joint="curve")
        for x, y in pts:
            r = 4 * s
            d.ellipse((x - r, y - r, x + r, y + r), fill=hex_rgb(col), outline=hex_rgb(BG), width=s)


class TrendWindow(ctk.CTkToplevel):
    def __init__(self, master, items):
        super().__init__(master)
        self.title("Trends by game")
        self.geometry("620x700+80+20")
        self.configure(fg_color=BG)
        self.after(150, self.lift)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkLabel(head, text="Trends by game", font=("Segoe UI Semibold", 18), text_color=TEXT).pack(anchor="w")
        legend = ctk.CTkFrame(head, fg_color="transparent")
        legend.pack(anchor="w", pady=(2, 0))
        for text, col in (("CPU peak", C_CPU), ("GPU peak", C_GPU), ("FPS average", VIOLET)):
            ctk.CTkLabel(legend, text=f"●  {text}", text_color=col, font=("Segoe UI Semibold", 11)).pack(
                side="left", padx=(0, 14))
        box = ctk.CTkScrollableFrame(self, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=8, pady=(4, 12))
        games = sessions.by_game(items)
        if not games:
            ctk.CTkLabel(box, text="No game sessions yet.", text_color=MUTED).pack(anchor="w", padx=10, pady=10)
            return
        for game, sms in sorted(games.items(), key=lambda kv: kv[1][-1].get("start", ""), reverse=True):
            card = ui.Card(box)
            card.pack(fill="x", padx=6, pady=6)
            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 0))
            ctk.CTkLabel(top, text=game, font=("Segoe UI Semibold", 14), text_color=TEXT).pack(side="left")
            ctk.CTkLabel(top, text=f"{len(sms)} session{'s' if len(sms) != 1 else ''}", font=("Segoe UI", 11),
                         text_color=MUTED).pack(side="right")
            TrendChart(card, sms).pack(fill="x", padx=6, pady=(4, 0))
            ctk.CTkLabel(card, text=sessions.trend_text(sms), font=("Segoe UI", 11), text_color=MUTED, anchor="w",
                         justify="left", wraplength=560).pack(fill="x", padx=14, pady=(2, 10))


class CompareWindow(ctk.CTkToplevel):
    def __init__(self, master, a, b):
        """a, b: (path, summary). Shown oldest on the left, so 'better'/'worse' reads as 'since then'."""
        super().__init__(master)
        if (a[1].get("start") or "") > (b[1].get("start") or ""):
            a, b = b, a
        self.title("Compare sessions")
        self.geometry("560x640+90+30")
        self.configure(fg_color=BG)
        self.after(150, self.lift)
        card = ui.Card(self)
        card.pack(fill="both", expand=True, padx=14, pady=14)
        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="both", expand=True, padx=14, pady=12)
        for c, wgt in ((0, 3), (1, 2), (2, 2), (3, 0)):
            grid.grid_columnconfigure(c, weight=wgt)

        def head(col, sm):
            txt = f"{sm.get('game', '?')}\n{(sm.get('start') or '').replace('T', '  ')[:-3]}"
            ctk.CTkLabel(grid, text=txt, font=("Segoe UI Semibold", 12), text_color=TEXT, justify="right",
                         anchor="e").grid(row=0, column=col, sticky="e", padx=6, pady=(0, 8))
        ctk.CTkLabel(grid, text="", width=10).grid(row=0, column=0)
        head(1, a[1])
        head(2, b[1])
        marks = {"better": ("▲ better", GREEN), "worse": ("▼ worse", RED), "same": ("=", MUTED)}
        for r, (label, ta, tb, verdict) in enumerate(sessions.compare(a[1], b[1]), start=1):
            bg = SURFACE_2 if r % 2 else "transparent"
            for c, (txt, col, anchor) in enumerate(((label, MUTED, "w"), (ta, TEXT, "e"), (tb, TEXT, "e"))):
                ctk.CTkLabel(grid, text=txt, text_color=col, anchor=anchor, fg_color=bg, corner_radius=0,
                             font=("Segoe UI Semibold" if c else "Segoe UI", 12)).grid(
                    row=r, column=c, sticky="ew", ipady=3, padx=0)
            mark, col = marks.get(verdict, ("", MUTED))
            ctk.CTkLabel(grid, text=mark, text_color=col, fg_color=bg, corner_radius=0, width=76, anchor="w",
                         font=("Segoe UI Semibold", 11)).grid(row=r, column=3, sticky="ew", ipady=3)
        ctk.CTkLabel(card, text="Left: the earlier session. ▲/▼ show how the later one did.",
                     font=("Segoe UI", 11), text_color=MUTED).pack(anchor="w", padx=16, pady=(0, 10))


class AdvisorWindow(ctk.CTkToplevel):
    """Profile suggestions, each with its reason and its own Apply button. Nothing applies by itself."""

    def __init__(self, master, title, suggestions, notes, used, on_apply):
        super().__init__(master)
        self.title(f"Suggestions - {title}")
        self.geometry("560x560+100+40")
        self.configure(fg_color=BG)
        self.after(150, self.lift)
        ctk.CTkLabel(self, text=f"Suggestions for {title}", font=("Segoe UI Semibold", 17),
                     text_color=TEXT).pack(anchor="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(self, text=f"Based on your last {used} session{'s' if used != 1 else ''} of 5+ minutes. "
                                "Nothing changes unless you press Apply.",
                     font=("Segoe UI", 11), text_color=MUTED).pack(anchor="w", padx=16, pady=(0, 6))
        box = ctk.CTkScrollableFrame(self, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=8, pady=(0, 12))
        for s in suggestions:
            card = ui.Card(box)
            card.pack(fill="x", padx=6, pady=5)
            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 0))
            ctk.CTkLabel(top, text=s["label"], font=("Segoe UI Semibold", 13), text_color=TEXT).pack(side="left")
            btn = ui.ghost_button(top, "Apply", None, width=70)
            btn.configure(command=lambda s=s, b=btn: self._apply(on_apply, s, b))
            btn.pack(side="right")
            ctk.CTkLabel(card, text=s["reason"], font=("Segoe UI", 11), text_color=MUTED, anchor="w",
                         justify="left", wraplength=480).pack(fill="x", padx=14, pady=(2, 10))
        for n in notes:
            ctk.CTkLabel(box, text=n, font=("Segoe UI", 12), text_color=TEXT if not suggestions else MUTED,
                         anchor="w", justify="left", wraplength=500).pack(fill="x", padx=12, pady=6)

    @staticmethod
    def _apply(on_apply, s, btn):
        on_apply(s["field"], s["value"])
        btn.configure(text="Applied ✓", state="disabled", text_color=GREEN)
