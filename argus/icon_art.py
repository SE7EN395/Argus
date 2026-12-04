"""The Argus icon: a sharp, glowing "A" crest on a dark plate with a neon rim and an amber eye-slit.

make_icon(size) draws it at any size (supersampled); tools/make_icon.py writes argus.ico from it.
Small sizes drop the glow and fine detail so the A stays bold and readable at 16 px.
"""
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from argus.ui_widgets import ACCENT, VIOLET, hex_rgb, mix

PLATE = (9, 12, 20, 255)
AMBER = (255, 176, 64, 255)
ICE = "#ecf4ff"


def _poly(points, S):
    return [(x * S, y * S) for x, y in points]


def _gradient(S, c0, c1, diagonal=True):
    g = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(g)
    for i in range(2 * S if diagonal else S):
        t = i / (2 * S if diagonal else S)
        col = hex_rgb(mix(c0, c1, t))
        if diagonal:
            gd.line([(i, 0), (0, i)], fill=col, width=2)
        else:
            gd.line([(0, i), (S, i)], fill=col)
    return g


def make_icon(size=64):
    small = size <= 32
    ss = 8 if small else 4
    S = size * ss
    cut = 0.20
    plate = [(cut, 0), (1 - cut, 0), (1, cut), (1, 1 - cut), (1 - cut, 1), (cut, 1), (0, 1 - cut), (0, cut)]

    # 1. dark chamfered plate
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(img).polygon(_poly(plate, S), fill=PLATE)

    # 2. neon rim: ring = plate minus an inset copy, filled with a blue->violet gradient
    inset = 0.055 if small else 0.045
    inner = [(0.5 + (x - 0.5) * (1 - 2 * inset), 0.5 + (y - 0.5) * (1 - 2 * inset)) for x, y in plate]
    outer_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(outer_mask).polygon(_poly(plate, S), fill=255)
    inner_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(inner_mask).polygon(_poly(inner, S), fill=255)
    ring = ImageChops.subtract(outer_mask, inner_mask)
    img.paste(_gradient(S, ACCENT, VIOLET), (0, 0), ring)

    # 3. the A (outer shape, then the counter cut out of it)
    a_outer = [(0.50, 0.13), (0.83, 0.85), (0.67, 0.85), (0.605, 0.70), (0.395, 0.70), (0.33, 0.85),
               (0.17, 0.85)]
    a_counter = [(0.50, 0.37), (0.572, 0.565), (0.428, 0.565)]
    a_mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(a_mask)
    md.polygon(_poly(a_outer, S), fill=255)
    md.polygon(_poly(a_counter, S), fill=0)

    if not small:                                   # soft glow behind the A
        glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        glow.paste(Image.new("RGBA", (S, S), hex_rgb(mix(ACCENT, VIOLET, 0.4), 200)), (0, 0), a_mask)
        glow = glow.filter(ImageFilter.GaussianBlur(S * 0.035))
        img = Image.alpha_composite(img, Image.composite(glow, Image.new("RGBA", (S, S), (0, 0, 0, 0)), outer_mask))

    # A body: ice-white at the apex fading to the accent colour at the feet
    body = _gradient(S, ICE, mix(ACCENT, VIOLET, 0.35), diagonal=False)
    img.paste(body, (0, 0), a_mask)

    # 4. amber eye-slit in the crossbar: the "all-seeing" nod
    cx, cy = 0.5, 0.633
    w, h = (0.095 if small else 0.085), (0.052 if small else 0.042)
    eye = _poly([(cx - w, cy), (cx, cy - h), (cx + w, cy), (cx, cy + h)], S)
    if not small:                                   # hot glow around the eye
        halo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(halo).polygon(eye, fill=(255, 150, 40, 255))
        halo = halo.filter(ImageFilter.GaussianBlur(S * 0.03))
        img = Image.alpha_composite(img, halo)
    d = ImageDraw.Draw(img)
    d.polygon(eye, fill=AMBER)

    # 5. swept wing blades on both sides for an aggressive, winged-crest silhouette
    if not small:
        col_a, col_b = hex_rgb(mix(ACCENT, VIOLET, 0.25)), hex_rgb(mix(ACCENT, VIOLET, 0.75))
        for sx in (1, -1):
            def mx(x):
                return 0.5 + sx * (x - 0.5)
            d.polygon(_poly([(mx(0.785), 0.56), (mx(0.935), 0.25), (mx(0.905), 0.53)], S), fill=col_a)
            d.polygon(_poly([(mx(0.80), 0.665), (mx(0.925), 0.41), (mx(0.89), 0.67)], S), fill=col_b)

    return img.resize((size, size), Image.LANCZOS)
