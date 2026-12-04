"""Anti-aliased widgets for Argus (rendered with Pillow, shown on Tk canvases).

Tk's own canvas draws jagged arcs/lines, so gauges, the live graph and the fan-curve
editor are drawn into an image at 2x and scaled down, which gives smooth edges, soft
glows and translucent fills.
"""
import math
import os
import tkinter as tk
import weakref
import time
from collections import OrderedDict, deque

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageTk

# ---- theme -------------------------------------------------------------------
BG = "#0d0f14"
SURFACE = "#151821"
SURFACE_2 = "#1c202b"
BORDER = "#252a36"
TEXT = "#e9ecf2"
MUTED = "#8a91a0"
DIM = "#555c6b"
ACCENT = "#5b8cff"
VIOLET = "#a07bff"
GREEN = "#38d39f"
YELLOW = "#f5c451"
ORANGE = "#ff8c42"
RED = "#ff5c6c"
C_CPU, C_GPU, C_FAN = ACCENT, GREEN, VIOLET

_FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
_font_cache = {}


def font(size, weight="regular"):
    files = {"regular": "segoeui.ttf", "semibold": "seguisb.ttf", "bold": "segoeuib.ttf"}
    key = (size, weight)
    if key not in _font_cache:
        try:
            _font_cache[key] = ImageFont.truetype(os.path.join(_FONT_DIR, files[weight]), size)
        except OSError:
            _font_cache[key] = ImageFont.load_default()
    return _font_cache[key]


def hex_rgb(h, a=255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def mix(c1, c2, t):
    a, b = hex_rgb(c1), hex_rgb(c2)
    return "#%02x%02x%02x" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


_HEAT = [(40, GREEN), (62, GREEN), (72, YELLOW), (82, ORANGE), (92, RED)]


def heat_color(t):
    """Smooth green -> yellow -> orange -> red."""
    if t is None:
        return DIM
    if t <= _HEAT[0][0]:
        return _HEAT[0][1]
    for (t0, c0), (t1, c1) in zip(_HEAT, _HEAT[1:]):
        if t <= t1:
            return mix(c0, c1, (t - t0) / (t1 - t0))
    return _HEAT[-1][1]


# ---- base --------------------------------------------------------------------
_CANVASES = weakref.WeakSet()


def redraw_dirty():
    """Draw every canvas whose update was skipped while the window wasn't visible. Cheap: call it
    on each UI poll so a missed <Map> event can never leave a panel blank."""
    for c in list(_CANVASES):
        try:
            if c._dirty:
                c.request()
        except tk.TclError:
            pass


def trim_memory():
    """Window just went to the tray: drop the cached renders (they are rebuilt when it is shown again),
    collect garbage and hand the freed pages back to Windows. Best effort, never raises."""
    try:
        import gc
        _RENDER_CACHE.clear()
        gc.collect()
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        ps = ctypes.windll.psapi
        ps.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        ps.EmptyWorkingSet(k32.GetCurrentProcess())
    except Exception:
        pass


def redraw_all():
    """Force a repaint of every canvas (after the window is shown again)."""
    for c in list(_CANVASES):
        try:
            c.request()
        except tk.TclError:
            pass


# Small LRU of finished gauge renders: key (everything that affects the pixels) -> (PIL image,
# PhotoImage). A gauge that flips between a few readings (a temperature wobbling around a point)
# then costs a dict lookup instead of a ~15 ms Pillow render.
_RENDER_CACHE = OrderedDict()
_RENDER_CACHE_MAX = 24
render_stats = {"hits": 0, "misses": 0}


class PilCanvas(tk.Canvas):
    SS = 2  # supersampling

    def __init__(self, master, height, bg=SURFACE, **kw):
        super().__init__(master, height=height, bg=bg, highlightthickness=0, bd=0, **kw)
        self._bg = bg
        self._photo = None
        self._shown_key = None
        self._job = None
        self._dirty = False
        _CANVASES.add(self)
        self.bind("<Configure>", lambda e: self.request())
        self.bind("<Map>", lambda e: self._dirty and self.request())

    def request(self):
        # Don't spend CPU/battery drawing while the window is hidden (tray) or the tab
        # isn't shown; redraw once when it becomes visible again.
        if not self.winfo_viewable():
            self._dirty = True
            return
        self._dirty = False
        if self._job is None:
            self._job = self.after_idle(self._render)

    def _render(self):
        self._job = None
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            self._dirty = True            # not laid out yet: try again instead of staying blank
            return
        key = self._cache_key(w, h)
        if key is not None and key == self._shown_key and self._photo is not None:
            return                        # exactly what is already on the canvas
        hit = _RENDER_CACHE.get(key) if key is not None else None
        if hit is not None:
            _RENDER_CACHE.move_to_end(key)
            render_stats["hits"] += 1
            photo = hit[1]
        else:
            img = self._paint(w, h)
            photo = ImageTk.PhotoImage(img)
            if key is not None:
                render_stats["misses"] += 1
                _RENDER_CACHE[key] = (img, photo)
                while len(_RENDER_CACHE) > _RENDER_CACHE_MAX:
                    _RENDER_CACHE.popitem(last=False)
        self._photo = photo
        self.delete("all")
        self.create_image(0, 0, anchor="nw", image=self._photo)
        self._shown_key = key
        self._after_render(w, h)

    def _paint(self, w, h):
        """Render the widget to a w x h PIL image (supersampled, then Lanczos downscaled)."""
        s = self.SS
        img = Image.new("RGBA", (w * s, h * s), hex_rgb(self._bg))
        self.draw(img, w * s, h * s, s)
        return img.resize((w, h), Image.LANCZOS)

    def _cache_key(self, w, h):  # override: hashable key of everything that affects the pixels
        return None              # None = never cache (graphs, editors, animated tiles)

    def _after_render(self, w, h):  # override: add cheap overlay items (animated sprites)
        pass

    def draw(self, img, w, h, s):  # override
        pass


def _arc_points(cx, cy, r, a0, a1, n=90):
    pts = []
    for i in range(n + 1):
        a = math.radians(a0 + (a1 - a0) * i / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _stroke(d, pts, color, width):
    d.line(pts, fill=color, width=width, joint="curve")
    r = width / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=color)


# ---- ring gauge --------------------------------------------------------------
class RingGauge(PilCanvas):
    """270-degree temperature ring with glow, big value and a sub-label."""
    LO, HI = 30, 100

    def __init__(self, master, title, height=150):
        super().__init__(master, height=height)
        self.title = title
        self.value = None
        self.text = "—"
        self.sub = ""
        self.asleep = False

    def set(self, value, text=None, sub="", asleep=False):
        if value is not None:
            value = float(round(value))       # whole degrees (all the big number shows): no repaint for jitter
        new = (value, text, sub, asleep)
        if new != getattr(self, "_last", None):
            self._last = new
            self.value, self.text, self.sub, self.asleep = value, text, sub, asleep
            self.request()

    def _cache_key(self, w, h):
        try:
            return ("ring", w, h, self._bg, self.title, self.value, self.text, self.sub, self.asleep)
        except Exception:
            return None

    def draw(self, img, w, h, s):
        d = ImageDraw.Draw(img)
        d.text((14 * s, 10 * s), self.title.upper(), font=font(11 * s, "semibold"), fill=MUTED)
        size = min(w - 24 * s, h - 34 * s)
        cx, cy = w / 2, 22 * s + size / 2
        r = size / 2 - 8 * s
        width = 11 * s
        a0, a1 = 135, 405
        _stroke(d, _arc_points(cx, cy, r, a0, a1), hex_rgb(BORDER), width)
        if self.value is not None and not self.asleep:
            frac = max(0.0, min(1.0, (self.value - self.LO) / (self.HI - self.LO)))
            color = heat_color(self.value)
            if frac > 0.005:
                pts = _arc_points(cx, cy, r, a0, a0 + (a1 - a0) * frac, n=max(4, int(90 * frac)))
                glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
                _stroke(ImageDraw.Draw(glow), pts, hex_rgb(color, 150), width + 6 * s)
                img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(7 * s)))
                d = ImageDraw.Draw(img)
                _stroke(d, pts, hex_rgb(color), width)
            main, main_col = (self.text or f"{self.value:.0f}"), TEXT
        else:
            main, main_col = (self.text or "—"), (MUTED if self.asleep else DIM)
        big = font((26 if len(main) > 3 else 38) * s, "semibold")
        tw = d.textlength(main, font=big)
        unit = "°" if (self.value is not None and not self.asleep and main[-1:].isdigit()) else ""
        d.text((cx - tw / 2, cy - (24 if len(main) <= 3 else 18) * s), main, font=big, fill=main_col)
        if unit:
            d.text((cx + tw / 2 + 1 * s, cy - 20 * s), unit, font=font(22 * s, "semibold"), fill=MUTED)
        if self.sub:
            f = font(11 * s)
            sw = d.textlength(self.sub, font=f)
            d.text((cx - sw / 2, cy + 40 * s), self.sub, font=f, fill=MUTED)    # below the two ends of the arc


# ---- fan tile ----------------------------------------------------------------
def _blades(d, cx, cy, R, angle, col):
    """Three fan blades rotated by `angle` degrees."""
    for k in range(3):
        a = math.radians(angle + k * 120)
        pts = [(cx, cy)]
        for j in range(9):
            t = a + math.radians(j * 7)
            rr = R * (0.35 + 0.65 * j / 8)
            pts.append((cx + rr * math.cos(t), cy + rr * math.sin(t)))
        for j in range(8, -1, -1):
            t = a + math.radians(j * 7 + 34)
            rr = R * (0.2 + 0.8 * j / 8) * 0.9
            pts.append((cx + rr * math.cos(t), cy + rr * math.sin(t)))
        d.polygon(pts, fill=col)


class FanTile(PilCanvas):
    """RPM readout with a spinning fan glyph. The glyph is a handful of pre-drawn frames
    swapped on a canvas item, so spinning costs almost nothing (no full redraw per frame)."""
    GLYPH_R = 13            # blade radius in display pixels
    FRAMES = 24             # the glyph repeats every 120 degrees
    _sprite_cache = {}      # (colour, scale) -> [PhotoImage, ...]

    def __init__(self, master, title, max_rpm, height=70):
        super().__init__(master, height=height)
        self.title, self.max_rpm = title, max_rpm
        self.rpm = None
        self.angle = 0.0
        self._item = None
        self._frame = 0
        self._frames = []
        self._pos = (0, 0)

    def set(self, rpm):
        if rpm != self.rpm:
            self.rpm = rpm
            self.request()

    def _cache_key(self, w, h):
        # Everything draw() uses. The spinning sprite is added by _after_render, not part of the image.
        return ("fan", w, h, self._bg, self.title, self.max_rpm, self.rpm)

    def _sprites(self, col):
        key = (col, self.winfo_fpixels("1i"))
        if key not in FanTile._sprite_cache:
            s, R = 4, self.GLYPH_R
            size = (2 * R + 4)
            frames = []
            for n in range(self.FRAMES):
                img = Image.new("RGBA", (size * s, size * s), (0, 0, 0, 0))
                d = ImageDraw.Draw(img)
                c = size * s / 2
                _blades(d, c, c, R * s, n * 120 / self.FRAMES, hex_rgb(col))
                d.ellipse((c - 3.5 * s, c - 3.5 * s, c + 3.5 * s, c + 3.5 * s), fill=hex_rgb(SURFACE))
                frames.append(ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS)))
            FanTile._sprite_cache[key] = frames
        return FanTile._sprite_cache[key]

    def _after_render(self, w, h):
        self._frames = self._sprites(VIOLET if self.rpm else DIM)
        self._pos = (w - 26, 26)                       # display pixels
        self._frame = int((self.angle % 120) / (120 / self.FRAMES)) % self.FRAMES
        self._item = self.create_image(*self._pos, image=self._frames[self._frame])

    def draw(self, img, w, h, s):
        d = ImageDraw.Draw(img)
        d.text((14 * s, 9 * s), self.title.upper(), font=font(11 * s, "semibold"), fill=MUTED)
        txt = "—" if self.rpm is None else ("Off" if self.rpm == 0 else f"{self.rpm:,}")
        d.text((14 * s, 24 * s), txt, font=font(22 * s, "semibold"), fill=TEXT)
        tw = d.textlength(txt, font=font(22 * s, "semibold"))
        if self.rpm:
            d.text((14 * s + tw + 5 * s, 34 * s), "RPM", font=font(10 * s), fill=MUTED)
        # speed bar
        y = h - 12 * s
        x0, x1 = 14 * s, w - 14 * s
        d.rounded_rectangle((x0, y, x1, y + 5 * s), radius=3 * s, fill=hex_rgb(BORDER))
        frac = 0 if not self.rpm else max(0.0, min(1.0, self.rpm / self.max_rpm))
        if frac > 0:
            xe = x0 + (x1 - x0) * frac
            bar = Image.new("RGBA", (int(xe - x0) + 1, 5 * s))
            bd = ImageDraw.Draw(bar)
            for i in range(bar.width):
                bd.line([(i, 0), (i, 5 * s)], fill=hex_rgb(mix(ACCENT, VIOLET, i / max(1, bar.width))))
            mask = Image.new("L", bar.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, bar.width - 1, 5 * s - 1), radius=3 * s, fill=255)
            img.paste(bar, (int(x0), int(y)), mask)

    def spin(self, dt):
        """Advance the glyph. Cheap: only swaps the sprite when the frame changes."""
        if not self.rpm or self._item is None or not self.winfo_viewable():
            return
        self.angle = (self.angle + dt * self.rpm * 0.02) % 360
        frame = int((self.angle % 120) / (120 / self.FRAMES)) % self.FRAMES
        if frame != self._frame:
            self._frame = frame
            self.itemconfigure(self._item, image=self._frames[frame])


# ---- live graph --------------------------------------------------------------
class LiveGraph(PilCanvas):
    LO, HI = 30, 100
    MIN_REPAINT_S = 0.9     # the line moves ~1 px per sample: repaint about once a second, not per sample

    def __init__(self, master, n=480, height=120):
        super().__init__(master, height=height)
        self.n = n
        self.cpu, self.gpu, self.fan = deque(maxlen=n), deque(maxlen=n), deque(maxlen=n)
        self._last_paint = 0.0
        self._later = None
        self._bg_key = None

    def push(self, cpu, gpu, fan_pct):
        self.cpu.append(cpu)
        self.gpu.append(gpu)
        self.fan.append(fan_pct)
        self._throttled_request()

    def _throttled_request(self):
        """request(), but at most once per MIN_REPAINT_S; a skipped one is replayed by a single
        trailing timer so the newest samples always get drawn."""
        wait = self._last_paint + self.MIN_REPAINT_S - time.monotonic()
        if wait <= 0:
            self._last_paint = time.monotonic()
            self.request()
        elif self._later is None:
            try:
                self._later = self.after(int(wait * 1000) + 20, self._trailing)
            except tk.TclError:
                self._later = None

    def _trailing(self):
        self._later = None
        self._last_paint = time.monotonic()
        try:
            self.request()
        except tk.TclError:
            pass

    # The grid and its labels never change: one cached PIL image per size. The three series are native
    # Tk canvas items rebuilt each repaint (about 1 ms), not a supersampled + Lanczos PIL render (~10-30 ms).
    def _render(self):
        self._job = None
        w, h = self.winfo_width(), self.winfo_height()
        if w < 10 or h < 10:
            self._dirty = True
            return
        if self._bg_key != (w, h) or self._photo is None:
            self._photo = ImageTk.PhotoImage(self._paint_grid(w, h))
            self._bg_key = (w, h)
            self.delete("all")
            self.create_image(0, 0, anchor="nw", image=self._photo)
        self.delete("series")
        left, right, top, bot = 34, w - 10, 10, h - 10
        step = (right - left) / max(1, self.n - 1)

        def y(v):
            v = max(self.LO, min(self.HI, v))
            return bot - (v - self.LO) / (self.HI - self.LO) * (bot - top)

        def segs(series, conv=lambda v: v):
            off = self.n - len(series)
            out, cur = [], []
            for i, v in enumerate(series):
                if v is None:
                    if len(cur) > 1:
                        out.append(cur)
                    cur = []
                    continue
                cur.append((left + (off + i) * step, y(conv(v))))
            if len(cur) > 1:
                out.append(cur)
            return out

        flat = lambda seg: [c for pt in seg for c in pt]
        fill = mix(SURFACE, C_CPU, 0.18)
        for seg in segs(self.cpu):
            self.create_polygon(flat(seg + [(seg[-1][0], bot), (seg[0][0], bot)]), fill=fill, outline="",
                                tags="series")
        fan_conv = lambda f: self.LO + f * (self.HI - self.LO) / 100
        for seg in segs(self.fan, fan_conv):
            self.create_line(flat(seg), fill=mix(SURFACE, C_FAN, 0.67), width=2, dash=(4, 3), tags="series")
        for series, col in ((self.gpu, C_GPU), (self.cpu, C_CPU)):
            for seg in segs(series):
                self.create_line(flat(seg), fill=col, width=2, tags="series")
        for series, col in ((self.gpu, C_GPU), (self.cpu, C_CPU)):
            if series and series[-1] is not None:
                yy = y(series[-1])
                self.create_oval(right - 4, yy - 4, right + 4, yy + 4, fill=col, outline=SURFACE, width=2,
                                 tags="series")

    def _paint_grid(self, w, h):
        s = self.SS
        img = Image.new("RGBA", (w * s, h * s), hex_rgb(self._bg))
        d = ImageDraw.Draw(img)
        top, bot = 10 * s, h * s - 10 * s
        for g in (40, 60, 80, 100):
            yy = bot - (g - self.LO) / (self.HI - self.LO) * (bot - top)
            d.line([(34 * s, yy), (w * s - 10 * s, yy)], fill=hex_rgb(BORDER), width=1 * s)
            d.text((6 * s, yy - 7 * s), f"{g}°", font=font(10 * s), fill=DIM)
        return img.resize((w, h), Image.LANCZOS)

    def draw(self, img, w, h, s):
        d = ImageDraw.Draw(img)
        left, right, top, bot = 34 * s, w - 10 * s, 10 * s, h - 10 * s

        def y(v):
            v = max(self.LO, min(self.HI, v))
            return bot - (v - self.LO) / (self.HI - self.LO) * (bot - top)

        for g in (40, 60, 80, 100):
            yy = y(g)
            d.line([(left, yy), (right, yy)], fill=hex_rgb(BORDER), width=1 * s)
            d.text((6 * s, yy - 7 * s), f"{g}°", font=font(10 * s), fill=DIM)
        step = (right - left) / max(1, self.n - 1)

        def pts(series, conv=lambda v: v):
            off = self.n - len(series)
            segs, cur = [], []
            for i, v in enumerate(series):
                if v is None:
                    if len(cur) > 1:
                        segs.append(cur)
                    cur = []
                    continue
                cur.append((left + (off + i) * step, y(conv(v))))
            if len(cur) > 1:
                segs.append(cur)
            return segs

        # translucent area under CPU
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        for seg in pts(self.cpu):
            ld.polygon(seg + [(seg[-1][0], bot), (seg[0][0], bot)], fill=hex_rgb(C_CPU, 46))
        img.alpha_composite(layer)
        d = ImageDraw.Draw(img)
        fan_conv = lambda f: self.LO + f * (self.HI - self.LO) / 100
        for seg in pts(self.fan, fan_conv):
            for i in range(0, len(seg) - 1, 2):     # dashed
                d.line(seg[i:i + 2], fill=hex_rgb(C_FAN, 170), width=2 * s)
        for series, col in ((self.gpu, C_GPU), (self.cpu, C_CPU)):
            for seg in pts(series):
                d.line(seg, fill=hex_rgb(col), width=2 * s + 1, joint="curve")
        # "now" dots
        for series, col in ((self.gpu, C_GPU), (self.cpu, C_CPU)):
            if series and series[-1] is not None:
                yy, xx = y(series[-1]), right
                d.ellipse((xx - 4 * s, yy - 4 * s, xx + 4 * s, yy + 4 * s), fill=hex_rgb(col),
                          outline=hex_rgb(SURFACE), width=2 * s)


# ---- fan-curve editor --------------------------------------------------------
class CurveEditor(PilCanvas):
    """Drag the points up/down to set fan speed per temperature. Shows where the
    current (smoothed) temperature sits on the curve."""
    T_LO, T_HI = 35, 95

    def __init__(self, master, points, max_rpm, on_change, on_commit, height=190):
        super().__init__(master, height=height)
        self.points = [list(p) for p in points]       # [[temp, rpm], ...]
        self.max_rpm = max_rpm
        self.on_change, self.on_commit = on_change, on_commit
        self.live_temp = None
        self.live_rpm = None
        self._drag = None
        self._hover = None
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", self._hover_move)
        self.bind("<Leave>", lambda e: self._set_hover(None))

    # geometry in *display* pixels
    def _box(self, w, h):
        return 42, w - 14, 12, h - 24

    def _xy(self, t, rpm, w, h):
        l, r, top, bot = self._box(w, h)
        x = l + (t - self.T_LO) / (self.T_HI - self.T_LO) * (r - l)
        y = bot - rpm / self.max_rpm * (bot - top)
        return x, y

    def _nearest(self, ex, ey):
        w, h = self.winfo_width(), self.winfo_height()
        best, bd = None, 18
        for i, (t, rpm) in enumerate(self.points):
            x, y = self._xy(t, rpm, w, h)
            dist = math.hypot(ex - x, ey - y)
            if dist < bd:
                best, bd = i, dist
        return best

    def _rpm_at(self, ey):
        w, h = self.winfo_width(), self.winfo_height()
        l, r, top, bot = self._box(w, h)
        v = (bot - ey) / (bot - top) * self.max_rpm
        return int(round(max(0, min(self.max_rpm, v)) / 100) * 100)

    def _press(self, e):
        self._drag = self._nearest(e.x, e.y)

    def _move(self, e):
        if self._drag is None:
            return
        rpm = self._rpm_at(e.y)
        if rpm != self.points[self._drag][1]:
            self.points[self._drag][1] = rpm
            self.on_change(self._drag, rpm)
            self.request()

    def _release(self, e):
        if self._drag is not None:
            self._drag = None
            self.on_commit()

    def _hover_move(self, e):
        self._set_hover(self._nearest(e.x, e.y))

    def _set_hover(self, i):
        if i != self._hover:
            self._hover = i
            self.configure(cursor="sb_v_double_arrow" if i is not None else "")
            self.request()

    def set_points(self, points):
        self.points = [list(p) for p in points]
        self.request()

    def set_live(self, temp, rpm):
        new = (None if temp is None else round(temp, 1), rpm)
        if new != (self.live_temp, self.live_rpm):
            self.live_temp, self.live_rpm = new
            self.request()

    def draw(self, img, w, h, s):
        d = ImageDraw.Draw(img)
        W, H = w / s, h / s
        l, r, top, bot = (v * s for v in self._box(W, H))

        def P(t, rpm):
            x, y = self._xy(t, rpm, W, H)
            return x * s, y * s

        for rpm in (0, 2000, 4000):
            yy = P(self.T_LO, rpm)[1]
            d.line([(l, yy), (r, yy)], fill=hex_rgb(BORDER), width=1 * s)
            d.text((4 * s, yy - 7 * s), f"{rpm // 1000}k", font=font(10 * s), fill=DIM)
        for t in (40, 50, 60, 70, 80, 90):
            xx = P(t, 0)[0]
            d.text((xx - 9 * s, bot + 5 * s), f"{t}°", font=font(10 * s), fill=DIM)

        pts = sorted(self.points)
        mono, top_rpm = [], 0
        for t, rpm in pts:
            top_rpm = max(top_rpm, rpm)
            mono.append((t, top_rpm))
        line = [P(self.T_LO, mono[0][1])] + [P(t, v) for t, v in mono] + [P(self.T_HI, mono[-1][1])]
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).polygon(line + [(line[-1][0], bot), (line[0][0], bot)],
                                      fill=hex_rgb(ACCENT, 40))
        img.alpha_composite(layer)
        d = ImageDraw.Draw(img)
        d.line(line, fill=hex_rgb(ACCENT), width=3 * s, joint="curve")

        # live marker
        tip = None
        if self.live_temp is not None:
            t = max(self.T_LO, min(self.T_HI, self.live_temp))
            x = P(t, 0)[0]
            for yy in range(int(top), int(bot), 8 * s):
                d.line([(x, yy), (x, min(bot, yy + 4 * s))], fill=hex_rgb(heat_color(t), 200), width=1 * s)
            if self.live_rpm is not None:
                px, py = P(t, self.live_rpm)
                d.ellipse((px - 6 * s, py - 6 * s, px + 6 * s, py + 6 * s), fill=hex_rgb(heat_color(t)),
                          outline=hex_rgb(SURFACE), width=2 * s)
                label = f"{self.live_temp:.0f}° → {self.live_rpm:,} rpm"
                f = font(11 * s, "semibold")
                tw = d.textlength(label, font=f)
                lx = min(px + 10 * s, r - tw - 8 * s)
                ly = max(top, py - 26 * s)
                tip = (lx, ly, tw, f, label)

        for i, (t, rpm) in enumerate(self.points):
            x, y = P(t, rpm)
            hot = i in (self._hover, self._drag)
            rr = (8 if hot else 6) * s
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=hex_rgb(TEXT if hot else ACCENT),
                      outline=hex_rgb(SURFACE), width=2 * s)
            if hot:
                label = "Off" if rpm == 0 else f"{rpm:,}"
                f = font(11 * s, "semibold")
                tw = d.textlength(label, font=f)
                lx = max(l, min(x - tw / 2, r - tw))
                d.text((lx, max(2 * s, y - 24 * s)), label, font=f, fill=TEXT)

        if tip:                                     # last, so that no curve point is drawn over it
            lx, ly, tw, f, label = tip
            d.rounded_rectangle((lx - 6 * s, ly - 2 * s, lx + tw + 6 * s, ly + 18 * s), radius=6 * s,
                                fill=hex_rgb(SURFACE_2))
            d.text((lx, ly), label, font=f, fill=TEXT)


# ---- small CTk helpers -------------------------------------------------------
class Card(ctk.CTkFrame):
    def __init__(self, master, **kw):
        super().__init__(master, fg_color=SURFACE, corner_radius=14, border_width=1,
                         border_color=BORDER, **kw)


class SettingRow(ctk.CTkFrame):
    """Title + muted description on the left, a switch on the right (none when `command` is None)."""

    def __init__(self, master, title, desc, value, command, extra=None):
        super().__init__(master, fg_color="transparent")
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self, text=title, font=("Segoe UI Semibold", 13), text_color=TEXT,
                     anchor="w", height=20).grid(row=0, column=0, sticky="w")
        if desc:
            ctk.CTkLabel(self, text=desc, font=("Segoe UI", 11), text_color=MUTED, anchor="w",
                         justify="left", wraplength=390 if extra is None else 300, height=16).grid(row=1, column=0, sticky="w")
        col = 1
        if extra is not None:
            extra(self).grid(row=0, column=col, rowspan=2, padx=(8, 8))
            col += 1
        if command is None:
            return
        self.switch = ctk.CTkSwitch(self, text="", width=46, command=command,
                                    progress_color=ACCENT, button_color=TEXT,
                                    button_hover_color="#ffffff", fg_color=BORDER)
        self.switch.grid(row=0, column=col, rowspan=2, sticky="e")
        if value:
            self.switch.select()

    def get(self):
        return self.switch.get()

    def select(self):
        self.switch.select()

    def deselect(self):
        self.switch.deselect()


def divider(master):
    return ctk.CTkFrame(master, height=1, fg_color=BORDER)


def segmented(master, values, command, **kw):
    return ctk.CTkSegmentedButton(
        master, values=values, command=command, font=("Segoe UI Semibold", 12),
        fg_color=SURFACE_2, selected_color=ACCENT, selected_hover_color="#4b7cf0",
        unselected_color=SURFACE_2, unselected_hover_color=BORDER, text_color=TEXT,
        corner_radius=10, **kw)


def ghost_button(master, text, command, width=90):
    return ctk.CTkButton(master, text=text, command=command, width=width, height=28,
                         corner_radius=8, fg_color=SURFACE_2, hover_color=BORDER,
                         border_width=1, border_color=BORDER, text_color=TEXT,
                         font=("Segoe UI Semibold", 12))


# ---- session timeline chart ----------------------------------------------------
class SessionChart(PilCanvas):
    """Temps (left axis, 30-100 C) + fan RPM (dashed, scaled to max) over a game session,
    with event markers (alerts red, fan dropouts orange)."""
    LO, HI = 30, 100

    def __init__(self, master, data, max_rpm, height=200):
        super().__init__(master, height=height)
        self.data = data
        self.max_rpm = max_rpm

    def draw(self, img, w, h, s):
        d = ImageDraw.Draw(img)
        tl = self.data.get("timeline") or []
        left, right, top, bot = 36 * s, w - 12 * s, 12 * s, h - 22 * s
        dur = max(1.0, self.data["summary"]["duration_s"])

        def X(t):
            return left + (right - left) * min(1.0, t / dur)

        def Y(v):
            v = max(self.LO, min(self.HI, v))
            return bot - (v - self.LO) / (self.HI - self.LO) * (bot - top)

        for g in (40, 60, 80, 100):
            d.line([(left, Y(g)), (right, Y(g))], fill=hex_rgb(BORDER), width=1 * s)
            d.text((6 * s, Y(g) - 7 * s), f"{g}°", font=font(10 * s), fill=DIM)
        mins = int(dur // 60)
        step = max(1, mins // 6) if mins else 1
        for m in range(0, mins + 1, step):
            x = X(m * 60)
            d.text((x - 6 * s, bot + 5 * s), f"{m}m", font=font(10 * s), fill=DIM)

        def series(idx, conv=lambda v: v):
            segs, cur = [], []
            for row in tl:
                v = row[idx]
                if v is None:
                    if len(cur) > 1:
                        segs.append(cur)
                    cur = []
                    continue
                cur.append((X(row[0]), Y(conv(v))))
            if len(cur) > 1:
                segs.append(cur)
            return segs

        fan = lambda r: self.LO + r / self.max_rpm * (self.HI - self.LO)
        for seg in series(3, fan):
            for i in range(0, len(seg) - 1, 2):
                d.line(seg[i:i + 2], fill=hex_rgb(C_FAN, 170), width=2 * s)
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        for seg in series(1):
            ld.polygon(seg + [(seg[-1][0], bot), (seg[0][0], bot)], fill=hex_rgb(C_CPU, 40))
        img.alpha_composite(layer)
        d = ImageDraw.Draw(img)
        for idx, col in ((2, C_GPU), (1, C_CPU)):
            for seg in series(idx):
                d.line(seg, fill=hex_rgb(col), width=2 * s + 1, joint="curve")
        for e in self.data.get("events", []):
            if e["kind"] in ("alert", "dropout"):
                x = X(e["t"])
                col = RED if e["kind"] == "alert" else ORANGE
                d.line([(x, top), (x, bot)], fill=hex_rgb(col, 200), width=1 * s)
                d.polygon([(x - 5 * s, top), (x + 5 * s, top), (x, top + 7 * s)], fill=hex_rgb(col))


# ---- pure text helpers (no Tk; unit-tested) -------------------------------------
import re as _re

_JUNK_MODELS = {"", "to be filled by o.e.m.", "system product name", "default string", "not applicable",
                "system version", "o.e.m."}


def _tidy(s):
    return _re.sub(r"\s+", " ", s or "").strip(" -,")


def clean_cpu_name(name):
    """'AMD Ryzen 7 260 w/ Radeon 780M Graphics' -> 'Ryzen 7 260'; 'Intel(R) Core(TM) i7-13620H' -> 'Core i7-13620H'."""
    s = _re.sub(r"\((?:R|TM)\)|[\u00ae\u2122]", "", name or "", flags=_re.I)
    s = _re.sub(r"\s+(?:with|w/)\s.*$", "", s, flags=_re.I)       # 'with Radeon Graphics', 'w/ Radeon 780M ...'
    s = _re.sub(r"\s+CPU\b.*$", "", s, flags=_re.I)                # 'CPU @ 2.40GHz'
    s = _re.sub(r"\b\d+-Core\b", "", s, flags=_re.I)
    s = _re.sub(r"\bProcessor\b", "", s, flags=_re.I)
    s = _re.sub(r"^\s*(?:\d+(?:st|nd|rd|th)\s+Gen\s+)?(?:AMD|Intel|Genuine\s*Intel)\b", "", _tidy(s), flags=_re.I)
    return _tidy(s)


def clean_model_name(name):
    """'HP Victus by HP Laptop 15-fb3xxx' -> 'Victus 15-fb3xxx'. Placeholder BIOS strings give ''."""
    s = _tidy(name)
    if s.lower() in _JUNK_MODELS:
        return ""
    s = _re.sub(r"\bby\s+HP\b", "", s, flags=_re.I)
    s = _re.sub(r"^\s*(?:HP|Hewlett[- ]Packard)\b", "", _tidy(s), flags=_re.I)
    s = _re.sub(r"\b(?:Gaming\s+)?(?:Laptop|Notebook)(?:\s+PC)?\b", "", s, flags=_re.I)
    return _tidy(s)


def clean_gpu_name(name):
    """'NVIDIA GeForce RTX 5050 Laptop GPU' -> 'RTX 5050'."""
    s = _re.sub(r"\((?:R|TM)\)|[\u00ae\u2122]", "", name or "", flags=_re.I)
    s = _re.sub(r"\b(?:NVIDIA|GeForce|Laptop GPU|Laptop|Graphics|AMD)\b", "", s, flags=_re.I)
    return _tidy(s)


def is_discrete_gpu(name):
    n = (name or "").lower()
    if "nvidia" in n or "geforce" in n or "quadro" in n:
        return True
    if "radeon" in n and _re.search(r"\b(rx|pro)\b", n):
        return True
    return "intel" in n and bool(_re.search(r"\barc\b", n))


def pick_gpu(names):
    """First discrete GPU in a Win32_VideoController name list, cleaned; '' when there is none."""
    for n in names or []:
        if is_discrete_gpu(n):
            return clean_gpu_name(n)
    return ""


HEADER_PLACEHOLDER = "Fan & power control"


def header_text(cpu="", model="", gpu=""):
    """Sub-title under 'Argus': whatever was detected, joined with ' · ', or the neutral placeholder."""
    parts = [p for p in (cpu, gpu, model) if p]
    return " \u00b7 ".join(parts) if parts else HEADER_PLACEHOLDER


def cap_label(mhz):
    """'Cap CPU at 4.2 GHz' for the configured game cap (generic wording if unset)."""
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        mhz = 0
    return f"Cap CPU at {mhz / 1000:.1f} GHz" if mhz > 0 else "Cap CPU speed in games"


def cpu_sub(ppt, mhz):
    """CPU gauge sub-label: whole watts, 0.1 GHz (so sub-visible changes keep the same string)."""
    bits = ([f"{ppt:.0f} W"] if ppt is not None else []) + ([f"{mhz / 1000:.1f} GHz"] if mhz else [])
    return " \u00b7 ".join(bits)


def gpu_sub(watts, mhz):
    """GPU gauge sub-label: whole watts, clock rounded to 10 MHz."""
    bits = ([f"{watts:.0f} W"] if watts is not None else []) + \
           ([f"{int(round(mhz / 10.0)) * 10} MHz"] if mhz else [])
    return " \u00b7 ".join(bits)
