import io
import math
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import resvg_py
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib import TTFont
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parents[2]
WORKSPACE = HERE.parent
BIRD_SVG = HERE / "Images" / "Icons" / "Kingfisher.svg"
NAVY = "#101D2B"
FONT = HERE / "Fonts" / "Outfit" / "static" / "Outfit-SemiBold.ttf"
TEXT = "KINGFISHER"
TRACKING = 0.06
SS = 4

SERVER = "kingfisher-server"
ANDROID = "kingfisher-android"
APPLE = "kingfisher-apple"
MAC = "kingfisher-mac"

WEB = "web/public/"
AND_APP = "androidApp/src/androidMain/res/"
AND_TV = "androidTvApp/src/androidMain/res/"
AND_SHARED = "android-shared/src/androidMain/res/"
XC = "iosApp/iosApp/Assets.xcassets/"
APPICON = XC + "AppIcon.appiconset/"
TVB = XC + "TVAppIcon.brandassets/"
TV_ICON = TVB + "App Icon.imagestack/"
TV_STORE = TVB + "App Icon - App Store.imagestack/"
MAC_XC = "KingfisherServer/Assets.xcassets/"

FULL = 0.66
ROUND = 0.62
MAC_BODY = 0.805
MAC_FILL = 0.62
ADAPTIVE_RADIUS = 33 / 108 * 0.96
MASKABLE_RADIUS = 0.40 * 0.92
BIRD_SLOT_FILL = 0.9
STACK_CAP = 0.095
STACK_TOP = 0.05
STACK_BOTTOM = 0.08
OPTICAL_BLEND = 0.4
STACK_GAP = 0.05
CORNER = 0.2
STROKE_HEIGHTS = (32, 64, 128)
STROKE_MULTIPLIERS = (1.5, 1.25, 1.0)
MARK_PAD = 0.01
INK_SCALE = 2
INK_THRESHOLD = 8

TARGETS = []


def t(repo, path, kind, size, mode, **params):
    TARGETS.append(dict(repo=repo, path=path, kind=kind, size=size, mode=mode, params=params))


t(SERVER, WEB + "silo-wordmark-sidebar.png", "bird", (191, 100), "RGBA", disp=40 / 100)
t(SERVER, "internal/mail/assets/silo-wordmark.png", "lockup", (448, 96), "RGBA", width_frac=0.99, height_frac=92 / 96, transparent=True, disp=0.5, verify=False)
t(SERVER, WEB + "silo-icon-128.webp", "icon", (128, 128), "RGB", fill=FULL)
t(SERVER, WEB + "silo-icon-1024.png", "icon", (1024, 1024), "RGB", fill=FULL)
t(SERVER, WEB + "favicon.ico", "icon", (48, 48), "RGBA", fill=0.72, corner=CORNER, ico=(16, 32, 48))
t(SERVER, WEB + "apple-touch-icon.png", "icon", (180, 180), "RGB", fill=FULL)
t(SERVER, WEB + "web-app-icon-192.png", "icon", (192, 192), "RGB", fill=FULL)
t(SERVER, WEB + "web-app-icon-512.png", "icon", (512, 512), "RGB", fill=FULL)
t(SERVER, WEB + "maskable-icon-512.png", "icon", (512, 512), "RGB", radius=MASKABLE_RADIUS)
t(SERVER, "assets/icon.png", "icon", (256, 256), "RGBA", fill=ROUND, corner=0.195)

for res, legacy in ((AND_APP, {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}),
                    (AND_TV, {"mdpi": 80, "hdpi": 120, "xhdpi": 160, "xxhdpi": 240, "xxxhdpi": 320})):
    for density, px in legacy.items():
        fg = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}[density]
        t(ANDROID, f"{res}mipmap-{density}/ic_launcher.png", "icon", (px, px), "RGB", fill=FULL)
        t(ANDROID, f"{res}mipmap-{density}/ic_launcher_foreground.png", "mark", (fg, fg), "RGBA", radius=ADAPTIVE_RADIUS)
t(ANDROID, AND_TV + "drawable/tv_banner.png", "lockup", (320, 180), "RGB", width_frac=0.555, height_frac=0.6, bird_k=4.4, gap_k=0.6)
t(ANDROID, AND_APP + "drawable/silo_wordmark.png", "bird", (764, 400), "RGBA", disp=72 / 764)
t(ANDROID, AND_APP + "drawable/kingfisher_lockup.png", "stacked", (764, 400), "RGBA", disp=64 / 400, verify=False)
t(ANDROID, AND_SHARED + "drawable-nodpi/silo_project_icon.png", "icon", (256, 256), "RGBA", fill=ROUND, corner=CORNER)
t(ANDROID, "assets/icon.png", "icon", (256, 256), "RGBA", fill=ROUND, corner=CORNER)
t(ANDROID, AND_TV + "drawable/silo_wordmark.xml", "android_vector", (764, 400), "VECTOR", dp=(76.4, 40), disp=26 / 400)
t(ANDROID, AND_TV + "drawable/silo_mark.xml", "android_mark", (30, 38.5), "VECTOR", tall=38.5, bird_w=30)

t(APPLE, APPICON + "AppIcon.png", "icon", (1024, 1024), "RGB", fill=FULL)
for base in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        px = base * scale
        t(APPLE, APPICON + f"AppIcon-mac-{base}x{base}@{scale}x.png", "mac", (px, px), "RGBA")
for stack, layer_sizes in ((TV_ICON, {"Content.png": (400, 240), "Content@2x.png": (800, 480)}),
                           (TV_STORE, {"Content.png": (1280, 768)})):
    for fname, size in layer_sizes.items():
        t(APPLE, f"{stack}Layer0.imagestacklayer/Content.imageset/{fname}", "tv_back", size, "RGB")
        t(APPLE, f"{stack}Layer1.imagestacklayer/Content.imageset/{fname}", "tv_front", size, "RGBA", height_frac=0.5)
for shelf, sizes in (("Top Shelf Image", {"Content.png": (1920, 720), "Content@2x.png": (3840, 1440)}),
                     ("Top Shelf Image Wide", {"Content.png": (2320, 720), "Content@2x.png": (4640, 1440)})):
    for fname, size in sizes.items():
        t(APPLE, f"{TVB}{shelf}.imageset/{fname}", "lockup", size, "RGB", width_frac=0.42, height_frac=0.3)
for px in (128, 256, 512):
    t(APPLE, XC + f"SiloProjectIcon.imageset/silo-project-icon-{px}.png", "icon", (px, px), "RGBA", fill=ROUND, corner=CORNER)
t(APPLE, XC + "SiloWordmark.imageset/silo-wordmark-white.svg", "svg_bird", (764, 400), "SVG", disp=68 / 764)
t(APPLE, XC + "KingfisherLockup.imageset/kingfisher-lockup-white.svg", "svg_stacked", (764, 400), "SVG", disp=132 / 764)
t(APPLE, XC + "KingfisherLockup.imageset/Contents.json", "imageset_json", (0, 0), "JSON", source=XC + "SiloWordmark.imageset/Contents.json", filename="kingfisher-lockup-white.svg")
t(APPLE, XC + "SiloMark.imageset/silo-mark-flat.svg", "svg_mark", (60, 77), "SVG", tall=77, bird_w=60)
t(APPLE, "assets/icon.png", "icon", (256, 256), "RGBA", fill=ROUND, corner=CORNER)

for base in (16, 32, 128, 256, 512):
    for scale in (1, 2):
        px = base * scale
        t(MAC, MAC_XC + f"AppIcon.appiconset/AppIcon-mac-{base}x{base}@{scale}x.png", "mac", (px, px), "RGBA", verify=False)
t(MAC, MAC_XC + "MenuBarIcon.imageset/menubar-mark.svg", "svg_mark", (60, 77), "SVG", tall=77, bird_w=60, m=3.3, px_h=18, margin=1, color="#000000")

COLOR_FILES = [
    (ANDROID, AND_APP + "values/colors.xml"),
    (ANDROID, AND_TV + "values/colors.xml"),
]


def fmt(nd):
    def f(v):
        return f"{v:.{nd}f}".rstrip("0").rstrip(".") if nd else str(round(v))
    return f


def load_bird():
    text = BIRD_SVG.read_text()
    d = re.search(r'<path d="([^"]+)"', text).group(1)
    base = float(re.search(r"stroke-width:([\d.]+)px", text).group(1))
    rec = RecordingPen()
    parse_path(d, rec)
    return rec, base


BIRD, BASE_STROKE = load_bird()
BG = tuple(int(NAVY[i:i + 2], 16) for i in (1, 3, 5))


def stroke_multiplier(height):
    return round(float(np.interp(height, STROKE_HEIGHTS, STROKE_MULTIPLIERS)), 2)


def solve_multiplier(height_of, disp=1.0):
    m = 1.0
    for _ in range(12):
        nm = stroke_multiplier(height_of(m) * disp)
        if nm == m:
            break
        m = nm
    return m


def bird_d(scale, tx, ty, nd=2):
    pen = SVGPathPen(None, ntos=fmt(nd))
    BIRD.replay(TransformPen(pen, (scale, 0, 0, scale, tx, ty)))
    return pen.getCommands()


def stroke_attrs(width, nd=3):
    return f'fill="none" stroke="#FFFFFF" stroke-width="{fmt(nd)(width)}" stroke-linecap="round" stroke-linejoin="round"'


def render_svg(svg, w, h):
    return Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h)))).convert("RGBA")


@lru_cache(maxsize=8)
def ink_alpha(m):
    px = round(1080 * INK_SCALE)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1080" width="{px}" height="{px}">'
        f'<path {stroke_attrs(BASE_STROKE * m)} d="{bird_d(1, 0, 0, 3)}"/></svg>'
    )
    return np.asarray(render_svg(svg, px, px).getchannel("A"))


@lru_cache(maxsize=None)
def ink(m):
    alpha = ink_alpha(m)
    ys, xs = np.nonzero(alpha > INK_THRESHOLD)
    x0, x1 = xs.min() / INK_SCALE, (xs.max() + 1) / INK_SCALE
    y0, y1 = ys.min() / INK_SCALE, (ys.max() + 1) / INK_SCALE
    weights = alpha.astype(np.float64)
    centroid = (weights.sum(axis=0) * (np.arange(alpha.shape[1]) + 0.5)).sum() / weights.sum() / INK_SCALE
    offset = OPTICAL_BLEND * ((x0 + x1) / 2 - centroid)
    return dict(x0=x0, y0=y0, x1=x1, y1=y1, w=x1 - x0, h=y1 - y0, aspect=(x1 - x0) / (y1 - y0), offset=offset)


class Bird:
    def __init__(self, m, scale, cx, cy, shift=0.0):
        self.m, self.scale = m, scale
        i = ink(m)
        self.w, self.h = i["w"] * scale, i["h"] * scale
        self.tx = cx + shift - scale * (i["x0"] + i["x1"]) / 2
        self.ty = cy - scale * (i["y0"] + i["y1"]) / 2

    @property
    def stroke(self):
        return BASE_STROKE * self.m * self.scale

    def path(self, nd=3):
        return (
            f'<path {stroke_attrs(self.stroke, nd)} d="{bird_d(self.scale, self.tx, self.ty, nd)}"/>'
        )

    def image(self, size):
        w, h = size
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">{self.path(3)}</svg>'
        return render_svg(svg, w, h)


def bird_in_box(cx, cy, box_w, box_h, optical=False, disp=1.0):
    def fit(m):
        a = ink(m)["aspect"]
        return (box_w, box_w / a) if box_w / box_h < a else (box_h * a, box_h)

    m = solve_multiplier(lambda mm: fit(mm)[1], disp)
    i = ink(m)
    iw, ih = fit(m)
    scale = ih / i["h"]
    return Bird(m, scale, cx, cy, i["offset"] * scale if optical else 0.0)


def bird_radial(cx, cy, radius_px):
    def far_units(m):
        i = ink(m)
        ys, xs = np.nonzero(ink_alpha(m) > INK_THRESHOLD)
        ox = (i["x0"] + i["x1"]) / 2 - i["offset"]
        oy = (i["y0"] + i["y1"]) / 2
        return np.sqrt(((xs + 0.5) / INK_SCALE - ox) ** 2 + ((ys + 0.5) / INK_SCALE - oy) ** 2).max()

    m = solve_multiplier(lambda mm: radius_px / far_units(mm) * ink(mm)["h"])
    i = ink(m)
    scale = radius_px / far_units(m)
    return Bird(m, scale, cx, cy, i["offset"] * scale)


def bird_of_height(cx, cy, height, disp=1.0):
    m = stroke_multiplier(height * disp)
    return Bird(m, height / ink(m)["h"], cx, cy)


class Text:
    def __init__(self):
        self.font = TTFont(FONT)
        self.upm = self.font["head"].unitsPerEm
        cmap = self.font.getBestCmap()
        hmtx = self.font["hmtx"]
        gs = self.font.getGlyphSet()
        self.glyphs = []
        x = 0.0
        x0 = y0 = math.inf
        x1 = y1 = -math.inf
        for i, ch in enumerate(TEXT):
            name = cmap[ord(ch)]
            pen = BoundsPen(gs)
            gs[name].draw(pen)
            bx0, by0, bx1, by1 = pen.bounds
            x0, y0 = min(x0, x + bx0), min(y0, by0)
            x1, y1 = max(x1, x + bx1), max(y1, by1)
            self.glyphs.append((ch, name, x))
            x += hmtx[name][0] + (TRACKING * self.upm if i < len(TEXT) - 1 else 0)
        self.bounds = (x0, y0, x1, y1)
        self.gs = gs

    @property
    def aspect(self):
        x0, y0, x1, y1 = self.bounds
        return (x1 - x0) / (y1 - y0)

    def mask(self, height, frac_x=0.0, frac_y=0.0):
        x0, y0, x1, y1 = self.bounds
        scale = height / (y1 - y0)
        width = (x1 - x0) * scale
        tile_w, tile_h = math.ceil(width) + 2, math.ceil(height) + 2
        size_px = max(1, round(self.upm * scale * SS))
        font = ImageFont.truetype(str(FONT), size_px)
        real = size_px / self.upm / SS
        tile = Image.new("L", (tile_w * SS, tile_h * SS), 0)
        draw = ImageDraw.Draw(tile)
        base_y = (1 + frac_y + (y1 * real)) * SS
        for ch, _, gx in self.glyphs:
            draw.text(((1 + frac_x + (gx - x0) * real) * SS, base_y), ch, font=font, fill=255, anchor="ls")
        return tile.resize((tile_w, tile_h), Image.LANCZOS), width

    def svg_path(self, height, ox, oy):
        x0, y0, x1, y1 = self.bounds
        scale = height / (y1 - y0)
        parts = []
        for _, name, gx in self.glyphs:
            pen = SVGPathPen(self.gs, ntos=lambda v: f"{v:.2f}".rstrip("0").rstrip("."))
            tp = TransformPen(pen, (scale, 0, 0, -scale, ox + (gx - x0) * scale, oy + y1 * scale))
            self.gs[name].draw(tp)
            parts.append(pen.getCommands())
        return " ".join(parts), (x1 - x0) * scale


TEXTER = Text()


def white_on(mask_tile):
    white = Image.new("L", mask_tile.size, 255)
    return Image.merge("RGBA", (white, white, white, mask_tile))


def paste_text(canvas, x, y, height):
    ix, iy = math.floor(x), math.floor(y)
    tile, width = TEXTER.mask(height, x - ix, y - iy)
    canvas.alpha_composite(white_on(tile), (ix - 1, iy - 1))
    return width


def rounded_mask(size, radius_frac, inset=0.0):
    w, h = size
    big = Image.new("L", (w * SS, h * SS), 0)
    d = ImageDraw.Draw(big)
    ins = inset * w * SS
    d.rounded_rectangle((ins, ins, w * SS - 1 - ins, h * SS - 1 - ins), radius=radius_frac * (w - 2 * inset * w) * SS, fill=255)
    return big.resize((w, h), Image.LANCZOS)


def draw_icon(size, fill=None, radius=None, corner=None, transparent=False):
    w, h = size
    canvas = Image.new("RGBA", size, (0, 0, 0, 0) if transparent else BG + (255,))
    if radius is not None:
        bird = bird_radial(w / 2, h / 2, radius * w)
    else:
        bird = bird_in_box(w / 2, h / 2, fill * w, fill * h, optical=True)
    canvas.alpha_composite(bird.image(size))
    if corner is not None:
        canvas.putalpha(ImageChops.multiply(canvas.getchannel("A"), rounded_mask(size, corner)))
    return canvas


def draw_mac(size):
    s = size[0]
    body = round(s * MAC_BODY)
    off = (s - body) // 2
    tile = draw_icon((body, body), fill=MAC_FILL, corner=0.2237)
    shadow_a = Image.new("L", size, 0)
    shadow_a.paste(tile.getchannel("A"), (off, off + max(1, round(s * 0.012))))
    shadow_a = shadow_a.filter(ImageFilter.GaussianBlur(max(0.5, s * 0.012))).point(lambda v: int(v * 0.35))
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    out.putalpha(shadow_a)
    out.alpha_composite(tile, (off, off))
    return out


def lockup_metrics(w, h, width_frac, height_frac, bird_k, gap_k, aspect):
    r = TEXTER.aspect
    total_k = bird_k * aspect + gap_k + r
    th = min(w * width_frac / total_k, h * height_frac / bird_k)
    return th, bird_k * th, gap_k * th, r * th, total_k * th


def lockup_layout(size, width_frac, height_frac, bird_k=2.6, gap_k=0.9, disp=1.0):
    w, h = size
    m = solve_multiplier(lambda mm: lockup_metrics(w, h, width_frac, height_frac, bird_k, gap_k, ink(mm)["aspect"])[1], disp)
    th, bh, gap, tw, total = lockup_metrics(w, h, width_frac, height_frac, bird_k, gap_k, ink(m)["aspect"])
    return m, th, bh, gap, tw, total


def draw_lockup(size, width_frac, height_frac, transparent=False, bird_k=2.6, gap_k=0.9, disp=1.0):
    w, h = size
    canvas = Image.new("RGBA", size, (0, 0, 0, 0) if transparent else BG + (255,))
    m, th, bh, gap, tw, total = lockup_layout(size, width_frac, height_frac, bird_k, gap_k, disp)
    bw = bh * ink(m)["aspect"]
    x = (w - total) / 2
    bird = Bird(m, bh / ink(m)["h"], x + bw / 2, h / 2)
    canvas.alpha_composite(bird.image(size))
    paste_text(canvas, x + bw + gap, h / 2 - th / 2, th)
    return canvas


def bird_slot_bird(size, disp):
    w, h = size
    return bird_of_height(w / 2, h / 2, BIRD_SLOT_FILL * h, disp)


def stacked_geometry(size, disp):
    w, h = size
    cap = STACK_CAP * w
    top = STACK_TOP * h
    gap = STACK_GAP * h
    bh = h - top - STACK_BOTTOM * h - gap - cap
    m = stroke_multiplier(bh * disp)
    bw = bh * ink(m)["aspect"]
    tw = cap * TEXTER.aspect
    bird = Bird(m, bh / ink(m)["h"], w / 2, top + bh / 2)
    return bird, (w - tw) / 2, top + bh + gap, cap


def draw_bird_slot(size, disp):
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.alpha_composite(bird_slot_bird(size, disp).image(size))
    return canvas


def draw_stacked(size, disp):
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    bird, tx, ty, cap = stacked_geometry(size, disp)
    canvas.alpha_composite(bird.image(size))
    paste_text(canvas, tx, ty, cap)
    return canvas


def render(target):
    kind, size, p = target["kind"], target["size"], target["params"]
    if kind == "icon":
        return draw_icon(size, p.get("fill"), p.get("radius"), p.get("corner"))
    if kind == "mark":
        return draw_icon(size, radius=p["radius"], transparent=True)
    if kind == "mac":
        return draw_mac(size)
    if kind == "bird":
        return draw_bird_slot(size, p["disp"])
    if kind == "stacked":
        return draw_stacked(size, p["disp"])
    if kind == "lockup":
        return draw_lockup(size, p["width_frac"], p["height_frac"], p.get("transparent", False), p.get("bird_k", 2.6), p.get("gap_k", 0.9), p.get("disp", 1.0))
    if kind == "tv_back":
        return Image.new("RGBA", size, BG + (255,))
    if kind == "tv_front":
        w, h = size
        canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        canvas.alpha_composite(bird_in_box(w / 2, h / 2, w, h * p["height_frac"], optical=True).image(size))
        return canvas
    raise ValueError(kind)


def vector_geometry(target, nd):
    kind, size, p = target["kind"], target["size"], target["params"]
    if kind in ("svg_bird", "android_vector"):
        bird = bird_slot_bird(size, p["disp"])
        return size, bird, None
    if kind == "svg_stacked":
        bird, tx, ty, cap = stacked_geometry(size, p["disp"])
        text, _ = TEXTER.svg_path(cap, tx, ty)
        return size, bird, text
    if kind in ("svg_mark", "android_mark"):
        tall, bird_w = p["tall"], p["bird_w"]
        m = p.get("m") or solve_multiplier(lambda mm: bird_w / ink(mm)["aspect"])
        i = ink(m)
        view_w = i["w"] * (1 + 2 * MARK_PAD)
        view_h = view_w * tall / bird_w
        if "margin" in p:
            view_h = i["h"] * p["px_h"] / (p["px_h"] - 2 * p["margin"])
            view_w = i["w"] + view_h - i["h"]
        return (view_w, view_h), Bird(m, 1.0, view_w / 2, view_h / 2), None
    raise ValueError(kind)


def svg_text(target):
    (w, h), bird, text = vector_geometry(target, 2)
    f = fmt(3)
    text_path = f'<path fill="#FFFFFF" d="{text}"/>' if text else ""
    p = target["params"]
    out_w, out_h = (p["px_h"] * w / h, p["px_h"]) if "px_h" in p else (w, h)
    svg = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {f(w)} {f(h)}" width="{f(out_w)}" height="{f(out_h)}" role="img" aria-label="Kingfisher">'
        f'<title>Kingfisher</title>{bird.path(2)}{text_path}</svg>\n'
    )
    return svg.replace("#FFFFFF", p["color"]) if "color" in p else svg


def android_vector_text(target):
    (w, h), bird, _ = vector_geometry(target, 1)
    f = fmt(3)
    dp = target["params"]["dp"] if "dp" in target["params"] else (target["params"]["bird_w"], target["params"]["tall"])
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
        f'    android:width="{dp[0]}dp"\n'
        f'    android:height="{dp[1]}dp"\n'
        f'    android:viewportWidth="{f(w)}"\n'
        f'    android:viewportHeight="{f(h)}">\n'
        '    <path\n'
        '        android:fillColor="#00000000"\n'
        '        android:strokeColor="#FFFFFF"\n'
        f'        android:strokeWidth="{f(bird.stroke)}"\n'
        '        android:strokeLineCap="round"\n'
        '        android:strokeLineJoin="round"\n'
        f'        android:pathData="{bird_d(bird.scale, bird.tx, bird.ty, 1)}" />\n'
        '</vector>\n'
    )


def save_raster(img, dest, target):
    mode = target["mode"]
    ext = dest.suffix.lower()
    out = img.convert("RGB") if mode == "RGB" else img
    dest.parent.mkdir(parents=True, exist_ok=True)
    if ext == ".png":
        out.save(dest, "PNG", optimize=True)
    elif ext == ".webp":
        out.save(dest, "WEBP", lossless=True, method=6)
    elif ext == ".ico":
        sizes = target["params"]["ico"]
        frames = [render({**target, "size": (s, s)}) for s in sizes]
        big = frames[-1]
        big.save(dest, "ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    else:
        raise ValueError(ext)


def update_colors():
    hexval = "#FF{:02X}{:02X}{:02X}".format(*BG)
    for repo, rel in COLOR_FILES:
        path = WORKSPACE / repo / rel
        text = path.read_text()
        new = re.sub(r'(<color name="silo_icon_background">)[^<]*(</color>)', rf"\g<1>{hexval}\g<2>", text)
        if new != text:
            path.write_text(new)


def generate():
    for target in TARGETS:
        dest = WORKSPACE / target["repo"] / target["path"]
        kind = target["kind"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        if kind.startswith("svg_"):
            dest.write_text(svg_text(target))
        elif kind in ("android_vector", "android_mark"):
            dest.write_text(android_vector_text(target))
        elif kind == "imageset_json":
            source = (WORKSPACE / target["repo"] / target["params"]["source"]).read_text()
            old = re.search(r'"filename"\s*:\s*"([^"]+)"', source).group(1)
            dest.write_text(source.replace(old, target["params"]["filename"]))
        else:
            save_raster(render(target), dest, target)
    update_colors()
    print(f"generated {len(TARGETS)} targets")


def head_bytes(repo, path):
    return subprocess.check_output(["git", "-C", str(WORKSPACE / repo), "show", f"HEAD:{path}"])


def describe(data):
    im = Image.open(io.BytesIO(data))
    alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
    extra = ""
    if im.format == "ICO":
        extra = ",".join(f"{s[0]}" for s in sorted(im.info.get("sizes", [])))
    return im.format, im.size if im.format != "ICO" else max(im.info.get("sizes", [im.size])), alpha, extra


def verify():
    bad = 0
    rows = []
    for target in TARGETS:
        if target["kind"].startswith(("svg_", "android_", "imageset_")) or target["params"].get("verify") is False:
            continue
        new = (WORKSPACE / target["repo"] / target["path"]).read_bytes()
        old = head_bytes(target["repo"], target["path"])
        o, n = describe(old), describe(new)
        ok = o == n
        bad += not ok
        rows.append((("OK " if ok else "BAD"), target["repo"][10:], target["path"].split("/", 3)[-1][-60:], o, n))
    for r in rows:
        print(*r, sep=" | ")
    print("mismatches:", bad)
    return bad


if __name__ == "__main__":
    if "--verify" in sys.argv:
        sys.exit(1 if verify() else 0)
    generate()
