"""In-game readout: FPS, CPU and GPU temperature, CPU and GPU clock.

A click-through, always-on-top, per-pixel-transparent window. A dark glass card (soft gradient, thin
blue-to-violet rim) sits behind the text so it stays readable over bright scenes while the game still
shows through. FPS is the hero number, coloured by smoothness; temperatures turn warm at 80 C and hot at
90 C. Shows over borderless/windowed games; exclusive full-screen games draw over every desktop window
(use borderless full-screen in the game).
"""
import ctypes
import ctypes.wintypes as wt
import time
import tkinter as tk

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from argus.ui_widgets import font

GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, WS_EX_TOPMOST = 0x80, 0x08000000, 0x8
ULW_ALPHA, AC_SRC_OVER, AC_SRC_ALPHA = 2, 0, 1
CORNERS = ("Top left", "Top right", "Bottom left", "Bottom right")

PLATE_TOP, PLATE_BOTTOM = (14, 17, 27, 172), (8, 10, 16, 140)     # glass: ~67 % -> ~55 % opaque
RIM_LEFT, RIM_RIGHT = (91, 140, 255), (160, 123, 255)              # the app's accent -> violet
TEXT_RGB = (243, 246, 250)
LABEL_RGB = (172, 182, 200)
CLOCK_RGB = (205, 212, 226)
WARM_RGB, HOT_RGB = (255, 196, 110), (255, 120, 108)      # only when it matters: >= 80 and >= 90 C
FPS_GOOD, FPS_OK, FPS_LOW = (86, 222, 168), (245, 196, 81), (255, 110, 120)
REDRAW_MIN_S = 0.25                                         # FPS changes constantly: at most 4 redraws/s


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def _temp_rgb(t):
    return HOT_RGB if (t or 0) >= 90 else WARM_RGB if (t or 0) >= 80 else TEXT_RGB


def _fps_rgb(f):
    if f is None:
        return LABEL_RGB
    return FPS_GOOD if f >= 60 else FPS_OK if f >= 30 else FPS_LOW


def _num(v, fmt):
    return "—" if v is None else fmt(v)


def render(fps=None, cpu=None, gpu=None, cpu_mhz=None, gpu_mhz=None, scale=1.0):
    """The overlay picture (RGBA, straight alpha). Any reading may be None (shown as —)."""
    s = max(1.0, scale)
    ss = 4                                              # draw big, scale down: smooth edges
    k = s * ss
    f_hero, f_unit = font(int(30 * k), "semibold"), font(int(10 * k), "semibold")
    f_lab, f_temp, f_clk = font(int(10.5 * k), "semibold"), font(int(17 * k), "semibold"), font(int(12.5 * k))
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))

    hero = _num(fps, lambda v: f"{v:.0f}")
    rows = [("CPU", _num(cpu, lambda v: f"{v:.0f}°"), _num(cpu_mhz, lambda v: f"{v / 1000:.1f} GHz"), cpu),
            ("GPU", _num(gpu, lambda v: f"{v:.0f}°"), _num(gpu_mhz, lambda v: f"{v / 1000:.2f} GHz"), gpu)]

    pad, gap, rim = int(12 * k), int(12 * k), max(1, int(1.2 * k))
    # fixed reference widths: the card keeps its size whatever the numbers (no jitter while playing)
    hero_w = probe.textlength("888", font=f_hero)
    lab_w = max(probe.textlength(r[0], font=f_lab) for r in rows)
    temp_w = probe.textlength("88°", font=f_temp)
    clk_w = probe.textlength("8.88 GHz", font=f_clk)
    line = int(25 * k)
    W = int(pad + hero_w + gap + rim + gap + lab_w + int(8 * k) + temp_w + int(10 * k) + clk_w + pad)
    H = int(pad * 2 + line * len(rows))
    radius = int(12 * k)

    # glass plate: vertical gradient, rounded, with a thin gradient rim
    grad = Image.new("RGBA", (1, H))
    for y in range(H):
        t = y / max(1, H - 1)
        grad.putpixel((0, y), tuple(int(PLATE_TOP[i] + (PLATE_BOTTOM[i] - PLATE_TOP[i]) * t) for i in range(4)))
    grad = grad.resize((W, H))
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=radius, fill=255)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)

    rim_col = Image.new("RGBA", (W, 1))
    for x in range(W):
        t = x / max(1, W - 1)
        rim_col.putpixel((x, 0), tuple(int(RIM_LEFT[i] + (RIM_RIGHT[i] - RIM_LEFT[i]) * t) for i in range(3)) + (255,))
    rim_col = rim_col.resize((W, H))
    rim_mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(rim_mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=radius, outline=120, width=rim)
    img.alpha_composite(Image.composite(rim_col, Image.new("RGBA", (W, H), (0, 0, 0, 0)), rim_mask))

    def text(xy, msg, f, rgb, alpha=240, anchor="lm", glow=None):
        if glow:                                         # soft coloured halo behind the hero number
            g = Image.new("L", (W, H), 0)
            ImageDraw.Draw(g).text(xy, msg, font=f, fill=glow, anchor=anchor)
            g = g.filter(ImageFilter.GaussianBlur(5 * k))
            img.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (W, H), rgb).split(), g)))
        sh = Image.new("L", (W, H), 0)                   # crisp shadow: readable over bright scenes
        ImageDraw.Draw(sh).text((xy[0], xy[1] + int(1.2 * k)), msg, font=f, fill=int(alpha * 0.45), anchor=anchor)
        img.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (W, H), (0, 0, 0)).split(), sh)))
        m = Image.new("L", (W, H), 0)
        ImageDraw.Draw(m).text(xy, msg, font=f, fill=alpha, anchor=anchor)
        img.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", (W, H), rgb).split(), m)))

    # hero: FPS
    cx = pad + hero_w / 2
    frgb = _fps_rgb(fps)
    text((cx, H / 2 - int(5 * k)), hero, f_hero, frgb if fps is not None else LABEL_RGB,
         240 if fps is not None else 150, "mm", glow=70 if fps is not None else None)
    text((cx, H / 2 + int(17 * k)), "FPS", f_unit, LABEL_RGB, 210, "mm")

    # divider
    dx = int(pad + hero_w + gap)
    ImageDraw.Draw(img).line((dx, pad + int(3 * k), dx, H - pad - int(3 * k)), fill=(255, 255, 255, 38), width=rim)

    # rows: label · temperature · clock
    x_lab = dx + rim + gap
    x_temp = x_lab + lab_w + int(8 * k) + temp_w
    x_clk = x_temp + int(10 * k)
    for i, (label, temp_txt, clk_txt, t) in enumerate(rows):
        cy = pad + line * i + line // 2
        text((x_lab, cy), label, f_lab, LABEL_RGB, 220)
        text((x_temp, cy), temp_txt, f_temp, _temp_rgb(t) if t is not None else LABEL_RGB,
             240 if t is not None else 140, "rm")
        text((x_clk, cy + int(1 * k)), clk_txt, f_clk, CLOCK_RGB, 225 if clk_txt != "—" else 130)
    return img.resize((max(1, W // ss), max(1, H // ss)), Image.LANCZOS)


class GameOverlay(tk.Toplevel):
    def __init__(self, master, corner="Top left", opacity=None):
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.corner = corner
        self._styled = False
        self._shown = False
        self._img = None
        self._key = None
        self._pos = (0, 0)

    def _hwnd(self):
        return ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()

    def _style(self):
        """Layered (per-pixel alpha), click-through, no focus, hidden from Alt-Tab."""
        self.update_idletasks()
        u32 = ctypes.windll.user32
        hwnd = self._hwnd()
        style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        self._styled = True

    def _scale(self):
        try:
            return ctypes.windll.user32.GetDpiForSystem() / 96
        except Exception:
            return 1.0

    def _place(self):
        if self._img is None:
            return
        w, h = self._img.size
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        m = int(14 * self._scale())
        x = m if "left" in self.corner.lower() else sw - w - m
        y = m if "top" in self.corner.lower() else sh - h - int(60 * self._scale())
        self._pos = (x, y)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _present(self):
        """Hand the picture to Windows with per-pixel alpha (UpdateLayeredWindow)."""
        img = self._img
        if img is None or not self._styled:
            return
        w, h = img.size
        r, g, b, a = img.split()
        bgra = Image.merge("RGBA", (ImageChops.multiply(b, a), ImageChops.multiply(g, a),
                                    ImageChops.multiply(r, a), a)).tobytes()           # premultiplied
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        u32.GetDC.restype = ctypes.c_void_p
        g32.CreateCompatibleDC.restype = ctypes.c_void_p
        g32.CreateDIBSection.restype = ctypes.c_void_p
        g32.SelectObject.restype = ctypes.c_void_p
        screen = u32.GetDC(None)
        memdc = g32.CreateCompatibleDC(ctypes.c_void_p(screen))
        bi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        hbmp = g32.CreateDIBSection(ctypes.c_void_p(screen), ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        try:
            ctypes.memmove(bits, bgra, len(bgra))
            old = g32.SelectObject(ctypes.c_void_p(memdc), ctypes.c_void_p(hbmp))
            pt_dst, pt_src, size = wt.POINT(*self._pos), wt.POINT(0, 0), wt.SIZE(w, h)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            u32.UpdateLayeredWindow(ctypes.c_void_p(self._hwnd()), ctypes.c_void_p(screen), ctypes.byref(pt_dst),
                                    ctypes.byref(size), ctypes.c_void_p(memdc), ctypes.byref(pt_src), 0,
                                    ctypes.byref(blend), ULW_ALPHA)
            g32.SelectObject(ctypes.c_void_p(memdc), ctypes.c_void_p(old))
        finally:
            g32.DeleteObject(ctypes.c_void_p(hbmp))
            g32.DeleteDC(ctypes.c_void_p(memdc))
            u32.ReleaseDC(None, ctypes.c_void_p(screen))

    def set_corner(self, corner):
        self.corner = corner
        if self._shown:
            self._place()
            self._present()

    def show(self):
        if not self._shown:
            self.deiconify()
            if not self._styled:
                self._style()
            self._place()
            self._present()
            self.lift()
            self._shown = True

    def hide(self):
        if self._shown:
            self.withdraw()
            self._shown = False

    def update_values(self, fps=None, cpu=None, gpu=None, cpu_mhz=None, gpu_mhz=None):
        """Redraw only when a displayed number changes, and at most a few times a second."""
        key = (None if fps is None else round(fps), None if cpu is None else round(cpu),
               None if gpu is None else round(gpu), None if cpu_mhz is None else round(cpu_mhz / 100),
               None if gpu_mhz is None else round(gpu_mhz / 10))
        if key == self._key and self._img is not None:
            return
        now = time.monotonic()
        if self._img is not None and now - getattr(self, "_drawn_t", 0) < REDRAW_MIN_S:
            return
        self._drawn_t = now
        self._key = key
        self._img = render(fps, cpu, gpu, cpu_mhz, gpu_mhz, self._scale())
        if self._shown:
            self._place()
            self._present()
