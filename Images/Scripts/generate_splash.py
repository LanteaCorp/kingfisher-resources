import io
import math
import re
import subprocess
from pathlib import Path

import numpy as np
import resvg_py
from fontTools.pens.basePen import BasePen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib import TTFont
from PIL import Image

HERE = Path(__file__).resolve().parents[2]
WORKSPACE = HERE.parent
LOGO_SVG = HERE / "Images" / "Icons" / "Kingfisher.svg"
FONT = HERE / "Fonts" / "Outfit" / "static" / "Outfit-SemiBold.ttf"
TEXT = "KINGFISHER"
TRACKING = 0.06
FFMPEG = "/opt/homebrew/bin/ffmpeg"
FLATTEN_STEP = 0.25


def fmt(nd):
    def f(v):
        return f"{v:.{nd}f}".rstrip("0").rstrip(".") if nd else str(round(v))
    return f


def load_bird():
    text = LOGO_SVG.read_text()
    d = re.search(r'<path d="([^"]+)"', text).group(1)
    width = float(re.search(r"stroke-width:([\d.]+)px", text).group(1))
    rec = RecordingPen()
    parse_path(d, rec)
    pen = BoundsPen(None)
    rec.replay(pen)
    x0, y0, x1, y1 = pen.bounds
    return rec, width, (x0 - width / 2, y0 - width / 2, x1 + width / 2, y1 + width / 2)


BIRD, STROKE_WIDTH, BIRD_BOUNDS = load_bird()
BIRD_W = BIRD_BOUNDS[2] - BIRD_BOUNDS[0]
BIRD_H = BIRD_BOUNDS[3] - BIRD_BOUNDS[1]

COMP_W, COMP_H = 1920, 1080
FPS = 60
DURATION = 4.0
FRAME_COUNT = round(FPS * DURATION)
DRAW_START = 0.25
DRAW_END = 2.6
EASE_FRACTION = 0.12
TEXT_IN = 2.7
TEXT_FULL = 3.2
LOCKUP_HEIGHT = 0.74
TEXT_WIDTH = 0.85
TEXT_GAP = 0.1


class OpsPen(BasePen):
    def __init__(self):
        super().__init__(None)
        self.ops = []

    def _moveTo(self, p):
        self.ops.append(("M", p))

    def _lineTo(self, p):
        self.ops.append(("L", p))

    def _curveToOne(self, a, b, c):
        self.ops.append(("C", a, b, c))

    def _qCurveToOne(self, a, b):
        (x0, y0), (x1, y1), (x2, y2) = self._getCurrentPoint(), a, b
        self.ops.append(("C", (x0 + 2 / 3 * (x1 - x0), y0 + 2 / 3 * (y1 - y0)),
                         (x2 + 2 / 3 * (x1 - x2), y2 + 2 / 3 * (y1 - y2)), b))

    def _closePath(self):
        self.ops.append(("Z",))

    def _endPath(self):
        pass


def svg_d(ops, nd=2):
    f = fmt(nd)
    return " ".join(op[0] + " ".join(f"{f(x)} {f(y)}" for x, y in op[1:]) for op in ops)


def bird_ops(scale, ox, oy):
    pen = OpsPen()
    BIRD.replay(TransformPen(pen, (scale, 0, 0, scale, ox - BIRD_BOUNDS[0] * scale, oy - BIRD_BOUNDS[1] * scale)))
    return [(op[0], *[(round(x, 2), round(y, 2)) for x, y in op[1:]]) for op in pen.ops]


def flatten(ops):
    pts, cur = [], None
    for op in ops:
        if op[0] == "M":
            cur = np.array(op[1])
            pts.append(cur)
        elif op[0] == "C":
            p = [cur, *[np.array(q) for q in op[1:]]]
            reach = sum(math.hypot(*(p[i + 1] - p[i])) for i in range(3))
            n = max(8, math.ceil(reach / FLATTEN_STEP))
            t = np.linspace(0, 1, n + 1)[1:, None]
            curve = ((1 - t) ** 3) * p[0] + 3 * ((1 - t) ** 2) * t * p[1] + 3 * (1 - t) * t * t * p[2] + t ** 3 * p[3]
            pts.extend(curve)
            cur = p[3]
    pts = np.array(pts)
    cum = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(pts, axis=0).T))])
    return pts, cum


def trimmed(pts, cum, length):
    k = int(np.searchsorted(cum, length, side="right"))
    if k >= len(pts):
        return pts
    f = (length - cum[k - 1]) / (cum[k] - cum[k - 1])
    return np.vstack([pts[:k], pts[k - 1] + (pts[k] - pts[k - 1]) * f])

def text_metrics():
    font = TTFont(FONT)
    upm = font["head"].unitsPerEm
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    gs = font.getGlyphSet()
    glyphs, x = [], 0.0
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for i, ch in enumerate(TEXT):
        name = cmap[ord(ch)]
        pen = BoundsPen(gs)
        gs[name].draw(pen)
        bx0, by0, bx1, by1 = pen.bounds
        x0, y0, x1, y1 = min(x0, x + bx0), min(y0, by0), max(x1, x + bx1), max(y1, by1)
        glyphs.append((name, x))
        x += hmtx[name][0] + (TRACKING * upm if i < len(TEXT) - 1 else 0)
    return gs, glyphs, (x0, y0, x1, y1)


def text_ops(height, ox, oy):
    gs, glyphs, (x0, y0, x1, y1) = text_metrics()
    scale = height / (y1 - y0)
    pen = OpsPen()
    for name, gx in glyphs:
        gs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, ox + (gx - x0) * scale, oy + y1 * scale)))
    return pen.ops


def layout(wordmark):
    _, _, (x0, y0, x1, y1) = text_metrics()
    aspect = BIRD_W / BIRD_H
    text_aspect = (x1 - x0) / (y1 - y0)
    total = LOCKUP_HEIGHT * COMP_H
    bh = total / (1 + TEXT_GAP + TEXT_WIDTH * aspect / text_aspect)
    bw = bh * aspect
    th = TEXT_WIDTH * bw / text_aspect
    tw = th * text_aspect
    if not wordmark:
        return dict(scale=bh / BIRD_H, bird=((COMP_W - bw) / 2, (COMP_H - bh) / 2), text=None)
    top = (COMP_H - total) / 2
    return dict(scale=bh / BIRD_H, bird=((COMP_W - bw) / 2, top), text=((COMP_W - tw) / 2, top + bh + TEXT_GAP * bh, th))


def draw_progress(t):
    u = min(max((t - DRAW_START) / (DRAW_END - DRAW_START), 0.0), 1.0)
    a = EASE_FRACTION
    v = 1 / (1 - a)
    if u < a:
        return v * u * u / (2 * a)
    if u > 1 - a:
        return 1 - v * (1 - u) ** 2 / (2 * a)
    return v * (u - a / 2)


def text_opacity(t):
    u = min(max((t - TEXT_IN) / (TEXT_FULL - TEXT_IN), 0.0), 1.0)
    return u * u * (3 - 2 * u)


def rasterize(d, rule, w, h, ox, oy):
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{ox} {oy} {w} {h}" width="{w}" height="{h}">'
        f'<path fill="#FFFFFF" fill-rule="{rule}" d="{d}"/></svg>'
    )
    return alpha_of(svg, w, h)


def alpha_of(svg, w, h):
    img = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h))))
    return np.asarray(img.convert("RGBA").getchannel("A")).astype(np.float32) / 255


def scene(wordmark=True):
    lay = layout(wordmark)
    k = lay["scale"]
    bx, by = lay["bird"]
    bird = bird_ops(k, bx, by)
    pts, cum = flatten(bird)
    text = None
    if lay["text"]:
        tx, ty, th = lay["text"]
        text = [(op[0], *[(round(x, 2), round(y, 2)) for x, y in op[1:]]) for op in text_ops(th, tx, ty)]
    return dict(bird=bird, width=round(STROKE_WIDTH * k, 3), pts=pts, cum=cum, text=text, layout=lay)


def bird_box(sc):
    lay = sc["layout"]
    bx, by = lay["bird"]
    k = lay["scale"]
    x0, y0 = math.floor(bx) - 4, math.floor(by) - 4
    return x0, y0, math.ceil(bx + BIRD_W * k) + 4 - x0, math.ceil(by + BIRD_H * k) + 4 - y0


class Renderer:
    def __init__(self, sc):
        self.sc = sc
        self.box = bird_box(sc)
        self.text = rasterize(svg_d(sc["text"]), "nonzero", COMP_W, COMP_H, 0, 0) if sc["text"] else None

    def bird(self, t):
        x0, y0, w, h = self.box
        length = draw_progress(t) * self.sc["cum"][-1]
        if length <= 0:
            return np.zeros((h, w), np.float32)
        d = "M" + " L".join(f"{x:.3f} {y:.3f}" for x, y in trimmed(self.sc["pts"], self.sc["cum"], length))
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {y0} {w} {h}" width="{w}" height="{h}">'
            f'<path fill="none" stroke="#FFFFFF" stroke-width="{self.sc["width"]}" stroke-linecap="round" '
            f'stroke-linejoin="round" d="{d}"/></svg>'
        )
        return alpha_of(svg, w, h)

    def frame(self, t):
        out = np.zeros((COMP_H, COMP_W), np.float32)
        x0, y0, w, h = self.box
        out[y0:y0 + h, x0:x0 + w] = self.bird(t)
        if self.text is not None:
            out = np.maximum(out, self.text * text_opacity(t))
        return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


def encode(frames, size, fps, level, path):
    cmd = [
        FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{size[0]}x{size[1]}",
        "-r", str(fps), "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryslow", "-crf", "18",
        "-profile:v", "high", "-level:v", level, "-bf", "2", "-pix_fmt", "yuv420p", "-threads", "1",
        "-movflags", "+faststart", "-fflags", "+bitexact", "-flags:v", "+bitexact", "-map_metadata", "-1", str(path),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for f in frames:
        proc.stdin.write(f.tobytes())
    proc.stdin.close()
    if proc.wait():
        raise SystemExit(f"ffmpeg failed for {path}")



SWIFT = WORKSPACE / "kingfisher-apple/iosApp/iosApp/Components/StartupSplashAnimation.swift"
RAW = WORKSPACE / "kingfisher-android/android-shared/src/androidMain/res/raw"
PREVIEW = HERE / "preview"
OPS = {"M": 0, "L": 1, "C": 2, "Z": 3}


def swift_numbers(values, indent, per_line=12):
    f = fmt(2)
    items = [f(v) for v in values]
    lines = [", ".join(items[i:i + per_line]) for i in range(0, len(items), per_line)]
    return "[\n" + ",\n".join(indent + "    " + line for line in lines) + ",\n" + indent + "]" if items else "[]"


def ops_values(ops):
    out = []
    for op in ops:
        out.append(OPS[op[0]])
        for x, y in op[1:]:
            out += [x, y]
    return out


def swift_source(sc):
    wordmark = swift_numbers(ops_values(sc["text"]), "    ") if sc["text"] else "[]"
    return (
        "// Generated by kingfisher-resources/Images/Scripts/generate_splash.py from the Kingfisher\n"
        "// logo (Images/Icons/Kingfisher.svg) and Outfit wordmark. Do not edit by hand.\n"
        "import CoreGraphics\n\n"
        "enum StartupSplashAnimation {\n"
        f"    static let compositionSize = CGSize(width: {COMP_W}, height: {COMP_H})\n"
        f"    static let frameCount = {FRAME_COUNT}\n"
        f"    static let framesPerSecond: Double = {FPS}\n"
        f"    static let drawStart = {DRAW_START}\n"
        f"    static let drawEnd = {DRAW_END}\n"
        f"    static let easeFraction = {EASE_FRACTION}\n"
        f"    static let wordmarkFadeStart = {TEXT_IN}\n"
        f"    static let wordmarkFadeEnd = {TEXT_FULL}\n"
        f"    static let strokeWidth: Double = {fmt(3)(sc['width'])}\n\n"
        f"    static let bird: [Double] = {swift_numbers(ops_values(sc['bird']), '    ')}\n\n"
        f"    static let wordmark: [Double] = {wordmark}\n"
        "}\n"
    )


def contact_strip(video, path, times):
    frames = []
    for t in times:
        out = subprocess.run(
            [FFMPEG, "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-f", "image2pipe",
             "-vcodec", "png", "-"], capture_output=True, check=True).stdout
        frames.append(Image.open(io.BytesIO(out)).convert("RGB").resize((480, 270), Image.LANCZOS))
    cols = 6
    sheet = Image.new("RGB", (cols * 480 + (cols + 1) * 8, 2 * 270 + 3 * 8 + 2 * 22), (40, 40, 40))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(sheet)
    for i, (t, img) in enumerate(zip(times, frames)):
        x, y = 8 + (i % cols) * 488, 8 + (i // cols) * (270 + 30)
        sheet.paste(img, (x, y + 22))
        draw.text((x, y + 4), f"{t:.2f} s", fill=(220, 220, 220))
    sheet.save(path)


def main():
    import sys
    sc = scene("--no-wordmark" not in sys.argv)
    r = Renderer(sc)
    print(f"bird: {len(sc['bird'])} path commands, {len(sc['pts'])} flattened points, length {sc['cum'][-1]:.1f}, stroke {sc['width']}")
    SWIFT.write_text(swift_source(sc))
    frames = [r.frame(i / FPS) for i in range(FRAME_COUNT)]
    hd = RAW / "startup_splash_hd.mp4"
    encode(frames, (COMP_W, COMP_H), FPS, "4.2", hd)
    small = [np.asarray(Image.fromarray(f).resize((1280, 720), Image.LANCZOS)) for f in frames[::2]]
    encode(small, (1280, 720), FPS // 2, "3.1", RAW / "startup_splash.mp4")
    PREVIEW.mkdir(exist_ok=True)
    (PREVIEW / "splash.mp4").write_bytes(hd.read_bytes())
    contact_strip(hd, PREVIEW / "splash-strip.png", [0.3, 0.55, 0.8, 1.05, 1.3, 1.55, 1.8, 2.05, 2.3, 2.6, 2.95, 3.9])


if __name__ == "__main__":
    main()
