import sys
from pathlib import Path
from PIL import Image, ImageDraw
import io
import re

import resvg_py
import generate_assets as g

OUT = g.HERE / "preview"
OUT.mkdir(exist_ok=True)

ICONS = [t for t in g.TARGETS if t["kind"] in ("icon", "mark", "mac", "tv_back", "tv_front")]
WIDE = [t for t in g.TARGETS if t["kind"] in ("bird", "stacked", "lockup")]


def load(t):
    p = g.WORKSPACE / t["repo"] / t["path"]
    return Image.open(p).convert("RGBA")


def sheet(targets, name, bg, cell, cols):
    rows = (len(targets) + cols - 1) // cols
    img = Image.new("RGB", (cols * (cell[0] + 12) + 12, rows * (cell[1] + 28) + 12), bg)
    d = ImageDraw.Draw(img)
    for i, t in enumerate(targets):
        im = load(t)
        im.thumbnail(cell, Image.LANCZOS)
        x = 12 + (i % cols) * (cell[0] + 12)
        y = 12 + (i // cols) * (cell[1] + 28)
        tile = Image.new("RGBA", cell, bg + (255,))
        tile.alpha_composite(im, ((cell[0] - im.width) // 2, (cell[1] - im.height) // 2))
        img.paste(tile.convert("RGB"), (x, y))
        label = f'{t["repo"][10:]}:{Path(t["path"]).parent.name[-14:]}/{Path(t["path"]).name[-22:]} {t["size"][0]}x{t["size"][1]}'
        d.text((x, y + cell[1] + 4), label, fill=(150, 150, 150) if sum(bg) < 300 else (60, 60, 60))
    img.save(OUT / name)


for tag, bg in (("dark", (40, 40, 44)), ("light", (235, 235, 235))):
    sheet(ICONS, f"icons-{tag}.png", bg, (180, 180), 9)
    sheet(WIDE, f"wordmarks-lockups-{tag}.png", bg, (420, 240), 4)


def path_of(repo, rel):
    return g.WORKSPACE / repo / rel


def png_slot(path, box_w, box_h, scale=2, contain=True):
    im = Image.open(path).convert("RGBA")
    k = min(box_w / im.width, box_h / im.height)
    return im.resize((max(1, round(im.width * k * scale)), max(1, round(im.height * k * scale))), Image.LANCZOS)


def render_svg(svg, w, h):
    return Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h)))).convert("RGBA")


def svg_file_image(path, width=None, height=None, scale=2):
    text = path.read_text()
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', text).group(1).split()]
    if width is not None:
        w, h = width * scale, width * scale * vb[3] / vb[2]
    else:
        h, w = height * scale, height * scale * vb[2] / vb[3]
    return render_svg(text, max(1, round(w)), max(1, round(h)))


def android_xml_image(path, width=None, height=None, scale=2):
    text = path.read_text()
    vw = float(re.search(r'viewportWidth="([^"]+)"', text).group(1))
    vh = float(re.search(r'viewportHeight="([^"]+)"', text).group(1))
    d = re.search(r'pathData="([^"]+)"', text).group(1)
    sw = re.search(r'strokeWidth="([^"]+)"', text).group(1)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}"><path fill="none" stroke="#FFFFFF" stroke-width="{sw}" '
        f'stroke-linecap="round" stroke-linejoin="round" d="{d}"/></svg>'
    )
    if width is not None:
        w, h = width * scale, width * scale * vh / vw
    else:
        h, w = height * scale, height * scale * vw / vh
    return render_svg(svg, max(1, round(w)), max(1, round(h)))


def slots_sheet():
    srv, andr, apl = g.SERVER, g.ANDROID, g.APPLE
    web = path_of(srv, g.WEB + "silo-wordmark-sidebar.png")
    mail = path_of(srv, "internal/mail/assets/silo-wordmark.png")
    a_bird = path_of(andr, g.AND_APP + "drawable/silo_wordmark.png")
    a_lock = path_of(andr, g.AND_APP + "drawable/kingfisher_lockup.png")
    tv_bird = path_of(andr, g.AND_TV + "drawable/silo_wordmark.xml")
    tv_mark = path_of(andr, g.AND_TV + "drawable/silo_mark.xml")
    ap_bird = path_of(apl, g.XC + "SiloWordmark.imageset/silo-wordmark-white.svg")
    ap_lock = path_of(apl, g.XC + "KingfisherLockup.imageset/kingfisher-lockup-white.svg")
    ap_mark = path_of(apl, g.XC + "SiloMark.imageset/silo-mark-flat.svg")
    navy = g.BG + (255,)
    dark = (17, 17, 20, 255)
    S = 2
    items = []

    def boxed(label, box_w, box_h, img, bg=dark, radius=0, border=False):
        tile = Image.new("RGBA", (round(box_w * S), round(box_h * S)), (0, 0, 0, 0))
        mask = Image.new("L", tile.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, tile.width - 1, tile.height - 1), radius=radius * S, fill=255)
        base = Image.new("RGBA", tile.size, bg)
        base.alpha_composite(img, ((tile.width - img.width) // 2, (tile.height - img.height) // 2))
        tile.paste(base, (0, 0), mask)
        if border:
            ImageDraw.Draw(tile).rounded_rectangle((0, 0, tile.width - 1, tile.height - 1), radius=radius * S, outline=(255, 255, 255, 46))
        items.append((label, tile))

    for bw, bh, name in ((112, 48, "web sidebar"), (94, 40, "web mobile bar")):
        boxed(f"{name} {bw}x{bh}", bw, bh, png_slot(web, bw, bh), bg=(30, 30, 34, 255))
    im = Image.open(mail)
    k = min(1, 240 / im.width, 48 / im.height)
    dw, dh = max(1, round(im.width * k)), max(1, round(im.height * k))
    boxed(f"email header {dw}x{dh} in 240x48", 240, 48, im.resize((dw * S, dh * S), Image.LANCZOS), bg=(0x14, 0x14, 0x17, 255))
    for w in (68, 72, 84, 92, 96):
        boxed(f"apple bird w{w}", w, w * 400 / 764, svg_file_image(ap_bird, width=w), bg=(30, 30, 34, 255))
    for w in (132, 150):
        boxed(f"apple lockup w{w}", w, w * 400 / 764, svg_file_image(ap_lock, width=w), bg=(30, 30, 34, 255))
    for w in (72, 92):
        boxed(f"android bird w{w}dp", w, w * 400 / 764, png_slot(a_bird, w, w * 400 / 764), bg=(30, 30, 34, 255))
    boxed("android auth lockup h64dp", 122, 64, png_slot(a_lock, 10000, 64), bg=(30, 30, 34, 255))
    boxed("TV bar 26dp tall", 49.7, 26, android_xml_image(tv_bird, height=26), bg=(30, 30, 34, 255))
    boxed("TV change-account 63x32", 63, 32, android_xml_image(tv_bird, width=63), bg=(30, 30, 34, 255))
    boxed("TV marquee w75", 75, 39.3, android_xml_image(tv_bird, width=75), bg=(30, 30, 34, 255))
    boxed("apple setup tile 92 / mark h77", 92, 92, svg_file_image(ap_mark, height=77), bg=navy, radius=22, border=True)
    boxed("android setup tile 46dp / mark h38.5", 46, 46, android_xml_image(tv_mark, height=38.5), bg=navy, radius=11, border=True)

    cols = 4
    cw = max(t.width for _, t in items) + 24
    ch = max(t.height for _, t in items) + 40
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cw + 24, rows * ch + 24), (60, 60, 64))
    d = ImageDraw.Draw(sheet)
    for i, (label, tile) in enumerate(items):
        x, y = 24 + (i % cols) * cw, 24 + (i // cols) * ch
        sheet.paste(tile.convert("RGB"), (x, y), tile)
        d.text((x, y + tile.height + 6), label, fill=(190, 190, 190))
    sheet.save(OUT / "slots-actual-size.png")


def sizes_sheet():
    tile = g.WORKSPACE / g.APPLE / g.APPICON / "AppIcon.png"
    base = Image.open(tile).convert("RGB")
    sizes = (16, 32, 64, 128, 256)
    pad = 16
    width = sum(sizes) + pad * (len(sizes) + 1)
    out = Image.new("RGB", (width, 256 + 2 * pad + 20), (60, 60, 64))
    d = ImageDraw.Draw(out)
    x = pad
    for px in sizes:
        icon = g.draw_icon((px, px), fill=g.FULL).convert("RGB")
        out.paste(icon, (x, pad))
        d.text((x, pad + 256 + 4), f"{px}px", fill=(190, 190, 190))
        x += px + pad
    out.save(OUT / "icon-sizes.png")
    big = Image.new("RGB", (width * 4, 256 * 4 + 2 * pad), (60, 60, 64))
    x = pad
    for px in sizes[:3]:
        icon = g.draw_icon((px, px), fill=g.FULL).convert("RGB").resize((px * 8, px * 8), Image.NEAREST)
        big.paste(icon, (x, pad))
        x += px * 8 + pad
    big.crop((0, 0, x, 128 * 4 + 2 * pad)).save(OUT / "icon-sizes-zoom.png")


slots_sheet()
sizes_sheet()
