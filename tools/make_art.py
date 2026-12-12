"""Regenerate every PoE2 Gear Scout art asset in ../assets.

Build-time only. Needs Pillow (py -3 -m pip install --user pillow); the app itself
never imports Pillow. All artwork is drawn here from plain geometry, no outside art.

    py -3 tools/make_art.py                 writes assets/
    py -3 tools/make_art.py --sheet PATH    also writes a contact sheet to PATH

Design: a heater shield with a gold rim on near-black, carrying a compass star whose
north point is a bright gold arrow (the scout points the way up) and an amber gem at
its heart. The 16 and 24 px sizes use a simplified shield + bold up-arrow so they stay
legible. Palette is taken from the app's Tk colors (C_GOLD, C_BG, C_GOOD ...).
"""
import math
import os
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "assets")
FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")

# ---- palette (matches poe2_gear_scout.py)
BG = (11, 9, 7)            # C_BG   #0b0907
PANEL = (21, 17, 12)       # C_PANEL #15110c
EDGE = (75, 61, 39)        # C_EDGE #4b3d27
EDGE_HI = (138, 113, 72)   # C_EDGE_HI #8a7148
GOLD = (200, 170, 110)     # C_GOLD #c8aa6e
HEAD = (217, 191, 140)     # C_HEAD #d9bf8c
TEXT = (201, 195, 181)     # C_TEXT #c9c3b5
DIM = (125, 118, 102)      # C_DIM  #7d7666
GOOD = (111, 207, 95)      # C_GOOD #6fcf5f
MID = (224, 181, 74)       # C_MID  #e0b54a
BAD = (224, 87, 79)        # C_BAD  #e0574f
GOLD_LIGHT = (246, 222, 160)
GOLD_DARK = (122, 92, 44)
AMBER = (240, 150, 40)
AMBER_DARK = (150, 70, 10)


def font(names, size):
    for n in names:
        p = os.path.join(FONTS, n)
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


SERIF_BOLD = ("cambriab.ttf", "georgiab.ttf")
SERIF = ("cambria.ttc", "georgia.ttf")
SANS = ("segoeui.ttf",)
SANS_SEMI = ("seguisb.ttf", "segoeuib.ttf")


# ---------------------------------------------------------------- geometry
def bezier(p0, p1, p2, p3, n=24):
    pts = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
        pts.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
                    a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return pts


def shield(inset=0.0):
    """Heater shield in unit space (0..1), shrunk by `inset`."""
    l, r, t, b = 0.12 + inset, 0.88 - inset, 0.07 + inset * 0.9, 0.95 - inset * 1.25
    mid = 0.5
    # top edge with a shallow center notch, straight sides, curved to the tip
    top = [(l, t + 0.02), (mid - 0.12, t), (mid, t + 0.035), (mid + 0.12, t), (r, t + 0.02)]
    side_y = 0.47
    right = bezier((r, side_y), (r, 0.70 - inset * 0.3), (mid + 0.20, 0.84 - inset), (mid, b))
    left = bezier((mid, b), (mid - 0.20, 0.84 - inset), (l, 0.70 - inset * 0.3), (l, side_y))
    return top + [(r, side_y)] + right[1:] + left[1:]


def star(cx, cy, n_len, s_len, ew_len, w):
    """Compass star: returns list of (polygon, shade) facets. shade 'hi' or 'lo'."""
    out = []
    for ang, ln in ((-90, n_len), (0, ew_len), (90, s_len), (180, ew_len)):
        a = math.radians(ang)
        tip = (cx + math.cos(a) * ln, cy + math.sin(a) * ln)
        pa = math.radians(ang - 90)
        side1 = (cx + math.cos(pa) * w, cy + math.sin(pa) * w)
        side2 = (cx - math.cos(pa) * w, cy - math.sin(pa) * w)
        out.append(([tip, side1, (cx, cy)], ang, "hi"))
        out.append(([tip, (cx, cy), side2], ang, "lo"))
    return out


def scale(pts, s, ox=0, oy=0):
    return [(ox + x * s, oy + y * s) for x, y in pts]


# ---------------------------------------------------------------- painting helpers
def vgrad(size, c1, c2):
    w, h = size
    g = Image.linear_gradient("L").resize((w, h))
    return Image.composite(Image.new("RGBA", size, c2 + (255,)), Image.new("RGBA", size, c1 + (255,)), g)


def fill_poly(img, pts, paint):
    """Fill polygon with a solid color tuple or an RGBA image (gradient)."""
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    if isinstance(paint, tuple):
        paint = Image.new("RGBA", img.size, paint + (255,) if len(paint) == 3 else paint)
    img.alpha_composite(Image.composite(paint, Image.new("RGBA", img.size, (0, 0, 0, 0)), mask))


def downsample(img, px):
    return img.resize((px, px), Image.LANCZOS)


# ---------------------------------------------------------------- the icon
def icon_master(S=1024, detail=True):
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # soft drop shadow
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fill_poly(sh, scale(shield(), S, 0, S * 0.012), (0, 0, 0, 170))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(S * 0.012)))
    # gold rim
    fill_poly(img, scale(shield(), S), vgrad((S, S), GOLD_LIGHT, GOLD_DARK))
    # dark inner edge line + field
    fill_poly(img, scale(shield(0.045), S), (40, 30, 18))
    fill_poly(img, scale(shield(0.055), S), vgrad((S, S), (34, 27, 19), BG))
    if detail:
        # thin inner gold hairline
        d = ImageDraw.Draw(img)
        d.line(scale(shield(0.085), S) + [scale(shield(0.085), S)[0]], fill=EDGE + (255,), width=max(1, S // 170))
    # compass star
    cx, cy = 0.5 * S, 0.50 * S
    for poly, ang, shade in star(cx, cy, 0.33 * S, 0.27 * S, 0.24 * S, 0.09 * S):
        if ang == -90:
            col = GOLD_LIGHT if shade == "hi" else GOLD
        else:
            col = EDGE_HI if shade == "hi" else (92, 74, 46)
        fill_poly(img, poly, col)
    # north arrow barbs (makes the north point read as an upward arrow)
    bw = 0.16 * S
    by = cy - 0.19 * S
    fill_poly(img, [(cx, cy - 0.33 * S), (cx - bw, by), (cx - 0.09 * S, by), (cx, cy - 0.29 * S)], GOLD_LIGHT)
    fill_poly(img, [(cx, cy - 0.33 * S), (cx + bw, by), (cx + 0.09 * S, by), (cx, cy - 0.29 * S)], GOLD)
    # gem at the heart
    r = 0.075 * S
    d = ImageDraw.Draw(img)
    d.ellipse((cx - r * 1.35, cy - r * 1.35, cx + r * 1.35, cy + r * 1.35), fill=(20, 15, 10, 255))
    d.ellipse((cx - r * 1.18, cy - r * 1.18, cx + r * 1.18, cy + r * 1.18), fill=GOLD + (255,))
    gem = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
    fill_poly(img, gem, AMBER_DARK)
    fill_poly(img, [(cx, cy - r), (cx + r, cy), (cx, cy), ], AMBER)
    fill_poly(img, [(cx, cy - r), (cx, cy), (cx - r, cy)], (255, 200, 110))
    if detail:
        hl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(hl).ellipse((cx - r * 0.45, cy - r * 0.62, cx - r * 0.05, cy - r * 0.22), fill=(255, 245, 220, 200))
        img.alpha_composite(hl.filter(ImageFilter.GaussianBlur(S * 0.004)))
    return img


def icon_small(px):
    """Hand-tuned 16/24 px: shield, thick rim, bold gold up-arrow, amber dot."""
    S = px * 16
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    fill_poly(img, scale(shield(-0.04), S), vgrad((S, S), GOLD_LIGHT, GOLD_DARK))
    fill_poly(img, scale(shield(0.07), S), vgrad((S, S), (36, 28, 18), BG))
    cx = 0.5 * S
    # arrow head + shaft
    fill_poly(img, [(cx, 0.17 * S), (0.80 * S, 0.50 * S), (0.20 * S, 0.50 * S)], GOLD_LIGHT)
    fill_poly(img, [(cx, 0.17 * S), (0.80 * S, 0.50 * S), (cx, 0.50 * S)], GOLD)
    sw = 0.11 * S
    fill_poly(img, [(cx - sw, 0.49 * S), (cx + sw, 0.49 * S), (cx + sw, 0.80 * S), (cx - sw, 0.80 * S)], GOLD)
    if px >= 32:                                   # amber gem set in the shaft, as on the big icon
        r, gy = 0.085 * S, 0.60 * S
        fill_poly(img, [(cx, gy - r), (cx + r, gy), (cx, gy + r), (cx - r, gy)], AMBER_DARK)
        fill_poly(img, [(cx, gy - r), (cx + r, gy), (cx, gy)], AMBER)
        fill_poly(img, [(cx, gy - r), (cx, gy), (cx - r, gy)], (255, 200, 110))
    return downsample(img, px)


def icon(px):
    if px <= 32:
        return icon_small(px)
    return downsample(icon_master(1024, detail=px >= 48), px)


# ---------------------------------------------------------------- SVG source
def write_svg(path):
    S = 256
    def pts(p):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in p)
    hexc = lambda c: "#%02x%02x%02x" % c[:3]
    cx, cy = 0.5 * S, 0.5 * S
    facets = []
    for poly, ang, shade in star(cx, cy, 0.33 * S, 0.27 * S, 0.24 * S, 0.09 * S):
        col = (GOLD_LIGHT if shade == "hi" else GOLD) if ang == -90 else (EDGE_HI if shade == "hi" else (92, 74, 46))
        facets.append(f'<polygon points="{pts(poly)}" fill="{hexc(col)}"/>')
    bw, by = 0.16 * S, cy - 0.19 * S
    facets.append(f'<polygon points="{pts([(cx, cy - .33*S), (cx - bw, by), (cx - .09*S, by), (cx, cy - .29*S)])}" fill="{hexc(GOLD_LIGHT)}"/>')
    facets.append(f'<polygon points="{pts([(cx, cy - .33*S), (cx + bw, by), (cx + .09*S, by), (cx, cy - .29*S)])}" fill="{hexc(GOLD)}"/>')
    r = 0.075 * S
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}" width="{S}" height="{S}">
  <!-- PoE2 Gear Scout app icon. Generated by tools/make_art.py; original artwork. -->
  <defs>
    <linearGradient id="rim" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{hexc(GOLD_LIGHT)}"/><stop offset="1" stop-color="{hexc(GOLD_DARK)}"/></linearGradient>
    <linearGradient id="field" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#221b13"/><stop offset="1" stop-color="{hexc(BG)}"/></linearGradient>
  </defs>
  <polygon points="{pts(scale(shield(), S))}" fill="url(#rim)"/>
  <polygon points="{pts(scale(shield(0.045), S))}" fill="#281e12"/>
  <polygon points="{pts(scale(shield(0.055), S))}" fill="url(#field)"/>
  <polygon points="{pts(scale(shield(0.085), S))}" fill="none" stroke="{hexc(EDGE)}" stroke-width="1.5"/>
  {chr(10).join('  ' + f for f in facets).strip()}
  <circle cx="{cx}" cy="{cy}" r="{r*1.35:.1f}" fill="#140f0a"/>
  <circle cx="{cx}" cy="{cy}" r="{r*1.18:.1f}" fill="{hexc(GOLD)}"/>
  <polygon points="{pts([(cx, cy-r), (cx+r, cy), (cx, cy+r), (cx-r, cy)])}" fill="{hexc(AMBER_DARK)}"/>
  <polygon points="{pts([(cx, cy-r), (cx+r, cy), (cx, cy)])}" fill="{hexc(AMBER)}"/>
  <polygon points="{pts([(cx, cy-r), (cx, cy), (cx-r, cy)])}" fill="#ffc86e"/>
</svg>
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


# ---------------------------------------------------------------- text helpers
def tracked_text(draw, xy, text, fnt, fill, tracking=0):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + tracking
    return x


def tracked_width(draw, text, fnt, tracking=0):
    return sum(draw.textlength(ch, font=fnt) for ch in text) + tracking * (len(text) - 1)


def gold_text_layer(size, xy, text, fnt, tracking, top=GOLD_LIGHT, bottom=GOLD_DARK):
    mask = Image.new("L", size, 0)
    tracked_text(ImageDraw.Draw(mask), xy, text, fnt, 255, tracking)
    grad = vgrad(size, top, bottom)
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    layer.paste(grad, (0, 0), mask)
    return layer, mask


# ---------------------------------------------------------------- logo
def logo(scale_f=1):
    W, H = 220 * scale_f, 40 * scale_f
    SS = 4  # supersample
    w, h = W * SS, H * SS
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ic = icon(H * SS - 2 * SS).resize((h - 2 * SS, h - 2 * SS), Image.LANCZOS) if False else icon_master(1024).resize((h - 2 * SS, h - 2 * SS), Image.LANCZOS)
    img.alpha_composite(ic, (0, SS))
    d = ImageDraw.Draw(img)
    fnt = font(SERIF_BOLD, int(23 * scale_f * SS))
    text = "GEAR SCOUT"
    track = 1.6 * scale_f * SS
    x0 = h + 6 * scale_f * SS
    bbox = d.textbbox((0, 0), "GEARSCOUT", font=fnt)
    th = bbox[3] - bbox[1]
    y0 = (h - th) / 2 - bbox[1]
    # dark outline for legibility on any dark bar
    layer, mask = gold_text_layer((w, h), (x0, y0), text, fnt, track, GOLD_LIGHT, (160, 124, 66))
    halo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    halo.putalpha(mask.filter(ImageFilter.MaxFilter(5)).point(lambda v: int(v * 0.85)))
    img.alpha_composite(halo)
    img.alpha_composite(layer)
    # thin rule under the wordmark, fading out to the right
    tw = tracked_width(d, text, fnt, track)
    ry = int(y0 + bbox[3] + 3 * scale_f * SS)
    rule = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rule)
    for i in range(int(tw)):
        a = int(200 * (1 - i / tw))
        rd.line([(x0 + i, ry), (x0 + i, ry + max(1, scale_f * SS // 2))], fill=EDGE_HI + (a,))
    img.alpha_composite(rule)
    return img.resize((W, H), Image.LANCZOS)


# ---------------------------------------------------------------- glyphs
def glyph(kind, px=18):
    SS = 16
    S = px * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = S / 18.0  # design on an 18-unit grid

    def P(*xy):
        return [(x * u, y * u) for x, y in xy]

    if kind == "upgrade":
        fill_poly(img, P((9, 1.5), (16.5, 9.5), (12, 9.5), (12, 16.5), (6, 16.5), (6, 9.5), (1.5, 9.5)), GOOD)
    elif kind == "downgrade":
        fill_poly(img, P((9, 16.5), (16.5, 8.5), (12, 8.5), (12, 1.5), (6, 1.5), (6, 8.5), (1.5, 8.5)), BAD)
    elif kind == "sidegrade":
        fill_poly(img, P((1, 9), (6.5, 3.5), (6.5, 7), (11.5, 7), (11.5, 3.5), (17, 9), (11.5, 14.5),
                         (11.5, 11), (6.5, 11), (6.5, 14.5)), MID)
    elif kind == "gear":            # small shield
        sp = [(x * 18 * u, y * 18 * u) for x, y in shield(-0.06)]
        fill_poly(img, sp, GOLD)
        sp2 = [(x * 18 * u, y * 18 * u) for x, y in shield(0.12)]
        fill_poly(img, sp2, (0, 0, 0, 0))
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).polygon(sp2, fill=255)
        img.putalpha(ImageChops.subtract(img.getchannel("A"), mask))
        fill_poly(img, P((9, 4.6), (12.2, 8.6), (9, 12.6), (5.8, 8.6)), AMBER)
        fill_poly(img, P((9, 4.6), (12.2, 8.6), (9, 8.6)), (255, 200, 110))
    elif kind == "craft":           # hammer striking a gem
        # gem (diamond)
        fill_poly(img, P((5, 9), (9, 13), (5, 17), (1, 13)), AMBER)
        fill_poly(img, P((5, 9), (9, 13), (5, 13)), (255, 200, 110))
        # hammer: rotated head + handle
        ang = math.radians(-45)
        def R(x, y, cx=11.5, cy=6.5):
            dx, dy = x - cx, y - cy
            return ((cx + dx * math.cos(ang) - dy * math.sin(ang)) * u,
                    (cy + dx * math.sin(ang) + dy * math.cos(ang)) * u)
        head = [R(7.5, 3.6), R(15.5, 3.6), R(15.5, 7.6), R(7.5, 7.6)]
        handle = [R(10.6, 7.4), R(12.4, 7.4), R(12.4, 17.5), R(10.6, 17.5)]
        fill_poly(img, handle, GOLD_DARK if False else EDGE_HI)
        fill_poly(img, head, GOLD)
    elif kind == "mordecai":        # the mentor's open book, a guiding flame above it
        fill_poly(img, P((1.2, 6.0), (8.5, 7.3), (8.5, 16.6), (1.2, 15.3)), GOLD)
        fill_poly(img, P((9.5, 7.3), (16.8, 6.0), (16.8, 15.3), (9.5, 16.6)), GOLD)
        fill_poly(img, P((8.5, 7.3), (9.5, 7.3), (9.5, 16.6), (8.5, 16.6)), GOLD_DARK)
        for y in (9.0, 11.0, 13.0):         # lines of text
            fill_poly(img, P((2.6, y), (7.4, y + 0.85), (7.4, y + 1.75), (2.6, y + 0.9)), GOLD_DARK)
            fill_poly(img, P((10.6, y + 0.85), (15.4, y), (15.4, y + 0.9), (10.6, y + 1.75)), GOLD_DARK)
        fill_poly(img, P((9, 0.6), (11.0, 3.3), (9, 5.6), (7.0, 3.3)), AMBER)
        fill_poly(img, P((9, 0.6), (11.0, 3.3), (9, 3.3)), (255, 200, 110))
    elif kind == "update":          # single circular arrow, gap at top-right
        w = 2.6 * u
        r = 6.0 * u
        cx = cy = 9.4 * u
        d.arc((cx - r, cy - r, cx + r, cy + r), -10, 250, fill=GOLD, width=int(w))
        a = math.radians(-10)                       # arrow head at the arc's start, pointing up
        ex, ey = cx + (r - w / 2) * math.cos(a), cy + (r - w / 2) * math.sin(a)
        L = 3.6 * u
        fill_poly(img, [(ex - L, ey + 0.3 * u), (ex + L, ey + 0.3 * u), (ex + 0.2 * u, ey - L * 1.05)], GOLD)
    return img.resize((px, px), Image.LANCZOS)


# ---------------------------------------------------------------- social preview
def social_preview():
    W, H = 1280, 640
    img = Image.new("RGBA", (W, H), BG + (255,))
    # radial warm glow behind the icon
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse((90, 90, 530, 530), fill=255)
    glow = glow.filter(ImageFilter.GaussianBlur(120))
    img.alpha_composite(Image.composite(Image.new("RGBA", (W, H), (70, 50, 22, 255)), Image.new("RGBA", (W, H), (0, 0, 0, 0)), glow.point(lambda v: v * 0.55)))
    # vignette
    vig = Image.new("L", (W, H), 0)
    ImageDraw.Draw(vig).rectangle((0, 0, W, H), fill=255)
    ImageDraw.Draw(vig).rounded_rectangle((60, 40, W - 60, H - 40), 200, fill=0)
    vig = vig.filter(ImageFilter.GaussianBlur(90))
    img.alpha_composite(Image.composite(Image.new("RGBA", (W, H), (0, 0, 0, 255)), Image.new("RGBA", (W, H), (0, 0, 0, 0)), vig.point(lambda v: v * 0.7)))
    d = ImageDraw.Draw(img)
    # frame with corner ornaments
    m = 26
    d.rectangle((m, m, W - m, H - m), outline=EDGE + (255,), width=2)
    d.rectangle((m + 7, m + 7, W - m - 7, H - m - 7), outline=(40, 32, 21, 255), width=1)
    for cx, cy in ((m, m), (W - m, m), (m, H - m), (W - m, H - m)):
        s = 11
        d.polygon([(cx, cy - s), (cx + s, cy), (cx, cy + s), (cx - s, cy)], fill=GOLD + (255,), outline=GOLD_DARK + (255,))
        d.polygon([(cx, cy - 4), (cx + 4, cy), (cx, cy + 4), (cx - 4, cy)], fill=BG + (255,))
    # icon
    ic = icon_master(1024).resize((340, 340), Image.LANCZOS)
    img.alpha_composite(ic, (110, 150))
    # text block
    x = 520
    small = font(SERIF_BOLD, 30)
    tracked_text(d, (x + 2, 150), "POE2", small, DIM + (255,), 8)
    title = font(SERIF_BOLD, 92)
    layer, mask = gold_text_layer((W, H), (x, 180), "GEAR SCOUT", title, 5)
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)
    tw = tracked_width(d, "GEAR SCOUT", title, 5)
    for i in range(int(tw)):
        a = int(220 * (1 - i / tw) ** 1.3)
        d.line([(x + i, 292), (x + i, 293)], fill=EDGE_HI + (a,))
    tag = font(("georgiai.ttf", "cambriai.ttf"), 34)
    d.text((x, 312), "Is it an upgrade? What should I craft?", font=tag, fill=TEXT + (255,))
    body = font(SANS, 26)
    feats = [("upgrade", "Ctrl+C an item: is it an upgrade? Stat by stat."),
             ("craft", "Ctrl+Alt+C: the next craft, ranked by value for cost."),
             ("gear", "Loads your gear from a Path of Building link.")]
    y = 388
    for g, line in feats:
        img.alpha_composite(glyph(g, 26), (x, y + 3))
        d.text((x + 42, y), line, font=body, fill=(214, 208, 194, 255))
        y += 46
    foot = font(SANS, 17)
    note = "Fan-made. Not affiliated with Grinding Gear Games."
    nw = d.textlength(note, font=foot)
    d.text(((W - nw) / 2, H - m - 40), note, font=foot, fill=DIM + (255,))
    return img.convert("RGB")


# ---------------------------------------------------------------- contact sheet
def contact_sheet(path, files):
    W, H = 1400, 1500
    sheet = Image.new("RGB", (W, H), (30, 30, 30))
    d = ImageDraw.Draw(sheet)
    lab = font(SANS, 16)
    # icons on dark, at 1x and 8x nearest-neighbor zoom
    y = 20
    for bg in (BG, PANEL, (235, 235, 235)):
        x = 20
        d.rectangle((10, y - 10, W - 10, y + 270), fill=bg)
        for px in (16, 24, 32, 48, 64, 128, 256):
            im = Image.open(files["ico"]).copy() if False else icon(px)
            sheet.paste(im, (x, y), im)
            d.text((x, y + px + 4), str(px), font=lab, fill=(150, 150, 150))
            x += px + 24
        for px in (16, 24, 32):
            im = icon(px).resize((px * 6, px * 6), Image.NEAREST)
            sheet.paste(im, (x, y), im)
            x += px * 6 + 16
        y += 290
    # logo on the app's background, 1x and 2x
    d.rectangle((10, y - 10, W - 10, y + 150), fill=BG)
    lg1 = Image.open(os.path.join(OUT, "logo.png"))
    lg2 = Image.open(os.path.join(OUT, "logo@2x.png"))
    sheet.paste(lg1, (20, y), lg1)
    sheet.paste(lg2, (280, y), lg2)
    big = lg1.resize((lg1.width * 3, lg1.height * 3), Image.NEAREST)
    # glyphs row
    gx = 800
    for name in ("upgrade", "sidegrade", "downgrade", "gear", "craft", "update", "mordecai"):
        g = Image.open(os.path.join(OUT, "glyphs", f"{name}.png"))
        sheet.paste(g, (gx, y), g)
        gz = g.resize((g.width * 4, g.height * 4), Image.NEAREST)
        sheet.paste(gz, (gx - 27, y + 30), gz)
        gx += 95
    y += 170
    # mock tab bar using the real glyphs
    d.rectangle((10, y - 10, W - 10, y + 50), fill=BG)
    fx = 20
    for name, text in (("gear", "Gear"), ("craft", "Crafting"), ("mordecai", "Mordecai"), ("update", "Update")):
        f = font(("georgia.ttf",), 12)
        tw = d.textlength(text, font=f)
        bw = int(tw + 18 + 30)
        d.rectangle((fx, y, fx + bw, y + 28), fill=(29, 23, 16), outline=EDGE)
        g = Image.open(os.path.join(OUT, "glyphs", f"{name}.png"))
        sheet.paste(g, (fx + 8, y + 5), g)
        d.text((fx + 32, y + 6), text, font=f, fill=GOLD)
        fx += bw + 8
    vf = font(("georgiab.ttf",), 17)
    for name, text, col in (("upgrade", "UPGRADE", GOOD), ("sidegrade", "SIDEGRADE", MID), ("downgrade", "NOT AN UPGRADE", BAD)):
        g = Image.open(os.path.join(OUT, "glyphs", f"{name}.png"))
        sheet.paste(g, (fx + 20, y + 5), g)
        d.text((fx + 44, y + 3), text, font=vf, fill=col)
        fx += int(d.textlength(text, font=vf)) + 70
    y += 60
    sp = Image.open(os.path.join(OUT, "social_preview.png")).resize((640, 320), Image.LANCZOS)
    sheet.paste(sp, (20, y))
    sp2 = Image.open(os.path.join(OUT, "social_preview.png")).crop((500, 100, 1240, 600)).resize((700, 473))
    sheet.paste(sp2, (680, y))
    sheet.save(path)


# ---------------------------------------------------------------- main
def main():
    os.makedirs(os.path.join(OUT, "glyphs"), exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = {px: icon(px) for px in sizes}
    imgs[256].save(os.path.join(OUT, "app.ico"), format="ICO", sizes=[(p, p) for p in sizes],
                   append_images=[imgs[p] for p in sizes if p != 256])
    imgs[256].save(os.path.join(OUT, "app_icon.png"))
    for p in (16, 32, 48, 64):
        imgs[p].save(os.path.join(OUT, f"app_icon_{p}.png"))
    write_svg(os.path.join(OUT, "app_icon.svg"))
    logo(1).save(os.path.join(OUT, "logo.png"))
    logo(2).save(os.path.join(OUT, "logo@2x.png"))
    for g in ("upgrade", "sidegrade", "downgrade", "gear", "craft", "update", "mordecai"):
        glyph(g, 18).save(os.path.join(OUT, "glyphs", f"{g}.png"))
        glyph(g, 36).save(os.path.join(OUT, "glyphs", f"{g}@2x.png"))
    social_preview().save(os.path.join(OUT, "social_preview.png"), optimize=True)
    if "--sheet" in sys.argv:
        contact_sheet(sys.argv[sys.argv.index("--sheet") + 1], {"ico": os.path.join(OUT, "app.ico")})
    print("assets written to", OUT)


if __name__ == "__main__":
    main()
