#!/usr/bin/env python3
"""
Vektorizator — paketna pretvorba JPG/PNG v SVG (lokalno).

Motorja:
  * VTracer (pip install vtracer)  — barvne slike, logotipi, ilustracije
  * potrace (apt install potrace)  — črno-beli znaki in skeni (neobvezno)

Zagon:
  python3 vektorizator.py                 # grafični vmesnik
  python3 vektorizator.py --help          # ukazna vrstica
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

try:
    from PIL import Image, ImageFilter, ImageOps
except ImportError:  # pragma: no cover
    sys.exit("Manjka Pillow:  pip install pillow")

try:
    import vtracer
except ImportError:  # pragma: no cover
    vtracer = None

APP_NAME = "Vektorizator"
VERSION = "1.0"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "vektorizator" / "nastavitve.json"

# --------------------------------------------------------------------------
# Nastavitve in prednastavitve
# --------------------------------------------------------------------------
DEFAULTS = {
    "mode": "color",          # color | bw
    "engine_bw": "potrace",   # potrace | vtracer   (samo za ČB)
    "colors": 8,              # 0 = brez redukcije (VTracer sam razvrsti barve)
    "palette": "",            # fiksna paleta, npr. "#000000, #e30613"
    "threshold": 128,         # prag za ČB
    "invert": False,
    "fill": "#000000",        # barva polnila za ČB
    "remove_bg": False,
    "bg_tol": 30,             # toleranca za ozadje (samo brez redukcije barv)
    "speckle": 4,             # odstrani madeže manjše od N px (na izvirni velikosti)
    "corner": 60,             # VTracer corner_threshold (stopinje)
    "length": 4.0,            # VTracer length_threshold
    "splice": 45,             # VTracer splice_threshold
    "curve": "spline",        # spline | polygon
    "precision": 2,           # decimalke koordinat
    "alphamax": 1.0,          # potrace gladkost vogalov (0 = ostri, 1.33 = mehki)
    "opttol": 0.2,            # potrace optimizacija krivulj
    "upscale_to": 2000,       # povečaj majhne slike do dolge stranice (0 = ne)
    "max_side": 5000,         # pomanjšaj prevelike slike
    "denoise": 3,             # mediani filter: 0, 3, 5
    "invert_shapes": "off",   # off | holes (notranje luknje/maske postanejo ploskve) | all (negativ)
    "invert_fill": "",        # barva obrnjenih ploskev; prazno = barva okoliške ploskve
    "unit": "px",             # px | mm
    "dpi": 300,               # za mm
}

PRESETS = {
    "Logotip (malo barv)": {
        "mode": "color", "colors": 6, "palette": "", "speckle": 8, "corner": 60,
        "length": 4.0, "splice": 45, "curve": "spline", "denoise": 3, "upscale_to": 2000,
    },
    "Ilustracija (več barv)": {
        "mode": "color", "colors": 24, "palette": "", "speckle": 4, "corner": 60,
        "length": 4.0, "splice": 45, "curve": "spline", "denoise": 3, "upscale_to": 1600,
    },
    "Črno-belo / sken": {
        "mode": "bw", "threshold": 128, "speckle": 6, "alphamax": 1.0, "opttol": 0.2,
        "remove_bg": True, "denoise": 3, "upscale_to": 2500,
    },
    "Fotografija (posterizacija)": {
        "mode": "color", "colors": 32, "palette": "", "speckle": 12, "corner": 60,
        "length": 5.0, "splice": 45, "curve": "spline", "denoise": 3, "upscale_to": 0,
        "max_side": 1600, "remove_bg": False,
    },
    "Tehnična risba (ostri vogali)": {
        "mode": "bw", "threshold": 140, "speckle": 4, "alphamax": 0.3, "opttol": 0.1,
        "remove_bg": True, "denoise": 0, "upscale_to": 2500,
    },
}


AUTO = "Samodejno (za vsako sliko)"
# ključi, ki jih določi samodejna prepoznava; ostale (enote, krivulje …) ostanejo uporabnikove
AUTO_KEYS = ("mode", "colors", "palette", "threshold", "invert", "remove_bg", "speckle",
             "denoise", "upscale_to", "max_side", "alphamax", "opttol", "length")


def have_potrace() -> bool:
    return shutil.which("potrace") is not None


# --------------------------------------------------------------------------
# Pomožne funkcije
# --------------------------------------------------------------------------
def parse_palette(text: str) -> list[tuple[int, int, int]]:
    out = []
    for tok in re.split(r"[,\s;]+", text or ""):
        tok = tok.strip().lstrip("#")
        if re.fullmatch(r"[0-9a-fA-F]{6}", tok):
            out.append(tuple(int(tok[i:i + 2], 16) for i in (0, 2, 4)))
        elif re.fullmatch(r"[0-9a-fA-F]{3}", tok):
            out.append(tuple(int(c * 2, 16) for c in tok))
    return out


def norm_hex(text: str, default="#000000") -> str:
    p = parse_palette(text)
    return "#%02x%02x%02x" % p[0] if p else default


def _quantize(rgb: Image.Image, colors: int, palette: list) -> Image.Image:
    """Zmanjša število barv brez rastriranja (dither) — robovi ostanejo čisti."""
    if palette:
        pal_img = Image.new("P", (1, 1))
        flat = [c for rgbt in palette for c in rgbt]
        flat += flat[-3:] * (256 - len(palette))
        pal_img.putpalette(flat)
        return rgb.quantize(palette=pal_img, dither=Image.Dither.NONE).convert("RGB")
    method = Image.Quantize.MEDIANCUT
    return rgb.quantize(colors=max(2, min(256, colors)), method=method, kmeans=3,
                        dither=Image.Dither.NONE).convert("RGB")


def _border_color(rgb: Image.Image) -> tuple:
    """Najpogostejša barva na robu slike = verjetno ozadje."""
    w, h = rgb.size
    px = rgb.load()
    step = max(1, (w + h) // 400)
    samples = []
    for x in range(0, w, step):
        samples += [px[x, 0], px[x, h - 1]]
    for y in range(0, h, step):
        samples += [px[0, y], px[w - 1, y]]
    return Counter(samples).most_common(1)[0][0]


def _snap_fills(svg: str, pal: list) -> str:
    cache = {}

    def rep(m):
        h = m.group(1)
        if h not in cache:
            c = parse_palette(h)[0]
            best = min(pal, key=lambda p: (p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2 + (p[2] - c[2]) ** 2)
            cache[h] = "#%02x%02x%02x" % best
        return f'fill="{cache[h]}"'
    return re.sub(r'fill="(#[0-9A-Fa-f]{6})"', rep, svg)


def _fmt(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return s or "0"


def _set_svg_size(svg: str, vb_w: float, vb_h: float, out_w: float, out_h: float, unit: str) -> str:
    """Nastavi width/height (px ali mm) in viewBox na korenskem <svg>."""
    m = re.search(r"<svg\b[^>]*>", svg, flags=re.S)
    if not m:
        return svg
    tag = m.group(0)
    vb = re.search(r'viewBox="([^"]*)"', tag)
    viewbox = vb.group(1) if vb else f"0 0 {_fmt(vb_w)} {_fmt(vb_h)}"
    new = re.sub(r'\s(width|height|viewBox|preserveAspectRatio)="[^"]*"', "", tag)
    suffix = "mm" if unit == "mm" else ""
    new = new[:-1].rstrip() + f' width="{_fmt(out_w)}{suffix}" height="{_fmt(out_h)}{suffix}" viewBox="{viewbox}">'
    return svg[:m.start()] + new + svg[m.end():]


def _holes(shape: Image.Image) -> Image.Image:
    """Vrne masko notranjih lukenj: prazna območja, ki niso povezana z robom slike.
    shape: 'L', 255 = ploskev."""
    try:
        import numpy as np
        from scipy import ndimage
        a = np.asarray(shape) > 127
        filled = ndimage.binary_fill_holes(a)
        return Image.fromarray(((filled & ~a) * 255).astype("uint8"), "L")
    except Exception:  # noqa: BLE001  — brez scipy: počasnejša pot s Pillow
        from PIL import ImageDraw
        w, h = shape.size
        empty = Image.new("L", (w + 2, h + 2), 255)
        empty.paste(shape.point(lambda v: 0 if v > 127 else 255), (1, 1))
        ImageDraw.floodfill(empty, (0, 0), 128, thresh=0)   # zunanje prazno → 128
        return empty.point(lambda v: 255 if v == 255 else 0).crop((1, 1, w + 1, h + 1))


def _dominant_color(rgb: Image.Image, mask: Image.Image) -> str:
    """Najpogostejša barva znotraj maske (255 = upoštevaj)."""
    q = rgb.quantize(colors=16, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    hist = q.histogram(mask=mask.point(lambda v: 255 if v > 127 else 0))
    if not any(hist):
        return "#000000"
    idx = max(range(len(hist)), key=hist.__getitem__)
    pal = q.getpalette()
    return "#%02x%02x%02x" % tuple(pal[idx * 3: idx * 3 + 3])


def _invert_target(shape: Image.Image, how: str) -> Image.Image:
    if how == "all":
        return ImageOps.invert(shape.point(lambda v: 255 if v > 127 else 0))
    return _holes(shape)


# --------------------------------------------------------------------------
# Motorja
# --------------------------------------------------------------------------
def _run_vtracer(rgba: Image.Image, cfg: dict) -> str:
    if vtracer is None:
        raise RuntimeError("Manjka VTracer:  pip install vtracer")
    if hasattr(vtracer, "Config"):  # vtracer 1.x
        c = vtracer.Config(**cfg)
        return vtracer.convert_pixels(rgba.tobytes(), rgba.width, rgba.height, c)
    # vtracer 0.6.x
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    return vtracer.convert_raw_image_to_svg(
        buf.getvalue(), img_format="png", colormode="color", hierarchical="stacked",
        mode=cfg.get("mode", "spline"), filter_speckle=cfg.get("filter_speckle", 4),
        color_precision=cfg.get("color_precision", 6), layer_difference=cfg.get("layer_difference", 16),
        corner_threshold=cfg.get("corner_threshold", 60), length_threshold=cfg.get("length_threshold", 4.0),
        max_iterations=10, splice_threshold=cfg.get("splice_threshold", 45),
        path_precision=cfg.get("path_precision", 2))


def _run_potrace(mask: Image.Image, o: dict) -> str:
    """mask: slika '1', kjer je 0 (črno) = oblika."""
    with tempfile.TemporaryDirectory(prefix="vekt_") as td:
        pbm = os.path.join(td, "in.pbm")
        mask.save(pbm)
        cmd = ["potrace", pbm, "-s", "-r", "72", "-o", "-",
               "-t", str(max(0, int(o["_speckle_px"]))),
               "-a", str(o["alphamax"]), "-O", str(o["opttol"]),
               "-C", norm_hex(o["fill"])]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if res.returncode != 0:
            raise RuntimeError("potrace: " + (res.stderr.strip() or "napaka"))
        svg = res.stdout
    svg = re.sub(r"<\?xml[^>]*\?>\s*|<!DOCTYPE[^>]*>\s*", "", svg, flags=re.S)
    svg = re.sub(r"<metadata>.*?</metadata>\s*", "", svg, flags=re.S)
    return svg


def _trace_mask(ink: Image.Image, o: dict, fill: str) -> str:
    """Enobarvno sledenje maske ink ('L', 255 = oblika)."""
    engine = o["engine_bw"] if (o["engine_bw"] != "potrace" or have_potrace()) else "vtracer"
    if engine == "potrace":
        mask = ImageOps.invert(ink).convert("1", dither=Image.Dither.NONE)
        oo = dict(o, fill=fill)
        return _run_potrace(mask, oo)
    rgba = Image.new("RGBA", ink.size, (0, 0, 0, 0))
    rgba.paste(Image.new("RGBA", ink.size, (0, 0, 0, 255)), mask=ink)
    svg = _run_vtracer(rgba, dict(
        clustering="color-cluster", color_precision=8, layer_difference=1,
        filter_speckle=max(0, o["_speckle_px"]), mode=o["curve"],
        corner_threshold=int(o["corner"]), length_threshold=float(o["length"]),
        splice_threshold=int(o["splice"]), path_precision=int(o["precision"])))
    svg = re.sub(r"<!--.*?-->\s*", "", svg, flags=re.S)
    return re.sub(r'fill="#[0-9A-Fa-f]{3,8}"', f'fill="{fill}"', svg)


# --------------------------------------------------------------------------
# Glavna pretvorba
# --------------------------------------------------------------------------
def convert_image(src: str | Path, opts: dict) -> tuple[str, dict]:
    """Vrne (svg_besedilo, statistika)."""
    o = dict(DEFAULTS)
    o.update(opts or {})
    t0 = time.time()

    im = Image.open(src)
    im = ImageOps.exif_transpose(im)
    dpi_in = im.info.get("dpi")
    im = im.convert("RGBA")
    W, H = im.size
    has_alpha = im.getchannel("A").getextrema()[0] < 250

    # povečava / pomanjšava
    long_side = max(W, H)
    s = 1.0
    if o["max_side"] and long_side > o["max_side"]:
        s = o["max_side"] / long_side
    elif o["upscale_to"] and long_side < o["upscale_to"]:
        s = min(o["upscale_to"] / long_side, 4.0)
    alpha = im.getchannel("A")
    rgb = im.convert("RGB")
    if has_alpha:  # prosojnost položi na belo, da kvantizacija ne dobi smeti
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(rgb, mask=alpha)
        rgb = bg
    if int(o["denoise"]) in (3, 5):  # pred povečavo, da učinkovito odstrani šum
        rgb = rgb.filter(ImageFilter.MedianFilter(int(o["denoise"])))
    if abs(s - 1.0) > 0.01:
        size = (max(1, round(W * s)), max(1, round(H * s)))
        rgb = rgb.resize(size, Image.LANCZOS)
        alpha = alpha.resize(size, Image.LANCZOS)
    w, h = rgb.size

    speckle_px = round(o["speckle"] * s * s)
    o["_speckle_px"] = speckle_px
    colors_used: list[str] = []

    if o["mode"] == "bw":
        gray = rgb.convert("L")
        thr = int(o["threshold"])
        ink = gray.point(lambda v: 255 if v < thr else 0)  # 255 = oblika
        if o["invert"]:
            ink = ImageOps.invert(ink)
        if has_alpha:
            ink = Image.composite(ink, Image.new("L", ink.size, 0), alpha.point(lambda a: 255 if a > 127 else 0))
        fill = norm_hex(o["fill"])
        inverted = o["invert_shapes"] in ("holes", "all")
        if inverted:
            ink = _invert_target(ink, o["invert_shapes"])
            fill = norm_hex(o["invert_fill"], fill) if o["invert_fill"].strip() else fill
        svg = _trace_mask(ink, o, fill)
        if not o["remove_bg"] and not inverted:
            svg = re.sub(r"(<svg\b[^>]*>)", r'\1<rect width="100%" height="100%" fill="#ffffff"/>', svg, count=1)
            colors_used.append("#ffffff")
        colors_used.append(fill)
    else:
        palette = parse_palette(o["palette"])
        quantized = bool(palette) or int(o["colors"]) > 0
        pal_rgb = []
        if quantized:
            rgb = _quantize(rgb, int(o["colors"]), palette)
            pal_rgb = [c for _, c in (rgb.getcolors(maxcolors=4096) or [])]
        out_alpha = alpha.point(lambda a: 255 if a > 127 else 0)
        if o["remove_bg"]:
            bgc = _border_color(rgb)
            tol = 0 if quantized else int(o["bg_tol"])
            r, g, b = rgb.split()
            def near(ch, c):
                return ch.point(lambda v: 255 if abs(v - c) <= tol else 0)
            from PIL import ImageChops
            same = ImageChops.multiply(ImageChops.multiply(near(r, bgc[0]), near(g, bgc[1])), near(b, bgc[2]))
            out_alpha = ImageChops.subtract(out_alpha, same)
        if o["invert_shapes"] in ("holes", "all"):
            # obrat: luknje/maske v ploskvah postanejo ploskve, ploskve postanejo prosojne
            if o["invert_fill"].strip():
                fill = norm_hex(o["invert_fill"])
            else:
                fill = _dominant_color(rgb, out_alpha)
            svg = _trace_mask(_invert_target(out_alpha, o["invert_shapes"]), o, fill)
            colors_used.append(fill)
        else:
            svg = None
        rgba = rgb.convert("RGBA")
        rgba.putalpha(out_alpha)
        svg = svg if svg is not None else _run_vtracer(rgba, dict(
            clustering="color-cluster",
            color_precision=8 if quantized else 6,
            layer_difference=1 if quantized else 16,
            filter_speckle=max(0, speckle_px), mode=o["curve"],
            corner_threshold=int(o["corner"]), length_threshold=float(o["length"]),
            splice_threshold=int(o["splice"]), path_precision=int(o["precision"])))
        svg = re.sub(r"<!--.*?-->\s*", "", svg, flags=re.S)
        if pal_rgb and not colors_used:  # zaokroži barve na točno paleto (VTracer pri spajanju madežev povpreči barve)
            svg = _snap_fills(svg, pal_rgb)

    # velikost izhoda
    if o["unit"] == "mm":
        dpi = float(o["dpi"] or (dpi_in[0] if dpi_in else 300))
        out_w, out_h = W / dpi * 25.4, H / dpi * 25.4
    else:
        out_w, out_h = W, H
    svg = _set_svg_size(svg, w, h, out_w, out_h, o["unit"])
    if not svg.lstrip().startswith("<?xml"):
        svg = '<?xml version="1.0" encoding="UTF-8"?>\n' + svg

    fills = re.findall(r'fill="(#[0-9A-Fa-f]{3,8})"', svg)
    if not colors_used:
        colors_used = [c.lower() for c, _ in Counter(f.lower() for f in fills).most_common()]
    stats = {
        "paths": svg.count("<path"),
        "colors": colors_used,
        "bytes": len(svg.encode("utf-8")),
        "seconds": round(time.time() - t0, 2),
        "size": (W, H),
        "trace_size": (w, h),
    }
    return svg, stats


# --------------------------------------------------------------------------
# Samodejna prepoznava vrste slike
# --------------------------------------------------------------------------
def _otsu(hist: list[int]) -> int:
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    w_b = sum_b = 0
    best, thr = -1.0, 128
    for t in range(256):
        w_b += hist[t]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += t * hist[t]
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        between = w_b * w_f * (m_b - m_f) ** 2
        if between > best + 1e-9:
            best, thr = between, round((m_b + m_f) / 2)   # sredina med razredoma: stabilno tudi pri čisti ČB
    return thr


def analyze_image(src: str | Path) -> tuple[dict, dict]:
    """Prepozna vrsto slike in vrne (nastavitve, opis).

    Vrste: bw (ČB znak/sken), line (ČB tanke črte), logo (malo barv),
    illustration (več ploskovnih barv), photo (prelivi, fotografija).
    """
    im = Image.open(src)
    fmt = (im.format or "").upper()
    im = ImageOps.exif_transpose(im).convert("RGBA")
    W, H = im.size
    long_side = max(W, H)

    small = im.copy()
    small.thumbnail((360, 360), Image.NEAREST)          # NEAREST ohrani izvirne barve
    a = small.getchannel("A")
    opaque_mask = a.point(lambda v: 255 if v > 127 else 0)
    n_px = small.width * small.height
    n_opaque = sum(1 for v in opaque_mask.tobytes() if v) or 1
    transparent_share = 1 - n_opaque / n_px
    rgb = Image.new("RGB", small.size, (255, 255, 255))
    rgb.paste(small.convert("RGB"), mask=opaque_mask)
    if fmt in ("JPEG", "JPG", "WEBP"):
        rgb_clean = rgb.filter(ImageFilter.MedianFilter(3))
    else:
        rgb_clean = rgb

    # nasičenost (samo neprosojne točke)
    sat = rgb_clean.convert("HSV").getchannel("S")
    sats = [s for s, m in zip(sat.tobytes(), opaque_mask.tobytes()) if m]
    grayish = sum(1 for v in sats if v < 40) / max(1, len(sats))

    # ČB: skoraj vse točke blizu obeh skrajnosti
    gray = rgb_clean.convert("L")
    gvals = [g for g, m in zip(gray.tobytes(), opaque_mask.tobytes()) if m]
    hist = [0] * 256
    for g in gvals:
        hist[g] += 1
    thr = _otsu(hist)
    dark = sum(hist[:thr])
    light = len(gvals) - dark
    lo = sum(hist[:max(0, thr - 50)])
    hi = sum(hist[min(255, thr + 50):])
    bimodal = (lo + hi) / max(1, len(gvals))

    # barve: koliko barv pokrije 97 % slike
    q = rgb_clean.quantize(colors=64, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    counts = sorted((c for c, _ in (q.getcolors(64) or [])), reverse=True)
    total = sum(counts) or 1
    acc, k97 = 0, 0
    for c in counts:
        acc += c
        k97 += 1
        if acc / total >= 0.97:
            break
    # združi podobne pomembne barve (odtenki zaradi JPEG / robov)
    pal = q.getpalette()[:64 * 3]
    sig = []
    for cnt, idx in sorted(q.getcolors(64) or [], reverse=True):
        if cnt / total < 0.004:
            continue
        c = tuple(pal[idx * 3: idx * 3 + 3])
        if all(sum((x - y) ** 2 for x, y in zip(c, d)) > 40 ** 2 for d in sig):
            sig.append(c)
    n_sig = len(sig)

    # prelivi: delež sosednjih točk z majhno, a neničelno razliko
    px = list(gray.tobytes())
    w = gray.width
    smooth = steps = 0
    for i in range(0, len(px) - w - 1, 3):
        d = abs(px[i] - px[i + 1]) + abs(px[i] - px[i + w])
        steps += 1
        if 2 <= d <= 14:
            smooth += 1
    gradient = smooth / max(1, steps)

    # ozadje: enoten rob
    bw_, bh_ = rgb_clean.size
    rp = rgb_clean.load()
    border = [rp[x, 0] for x in range(bw_)] + [rp[x, bh_ - 1] for x in range(bw_)] + \
             [rp[0, y] for y in range(bh_)] + [rp[bw_ - 1, y] for y in range(bh_)]
    bgc = Counter(border).most_common(1)[0][0]
    border_uniform = sum(1 for c in border if sum((x - y) ** 2 for x, y in zip(c, bgc)) < 35 ** 2) / len(border)

    # odločitev
    bg_dark = (0.299 * bgc[0] + 0.587 * bgc[1] + 0.114 * bgc[2]) < thr   # podlaga (rob slike) je temna
    if grayish > 0.97 and bimodal > 0.93:
        ink = (light if bg_dark else dark) / max(1, len(gvals))
        kind = "line" if ink < 0.06 else "bw"
    elif gradient > 0.22 and k97 > 24:
        kind = "photo"
    elif n_sig <= 8 and gradient < 0.15:
        kind = "logo"
    else:
        kind = "illustration"

    o = {}
    speck = max(2, round(long_side / 300))
    if kind in ("bw", "line"):
        invert = bg_dark                                  # svetlo besedilo na temni podlagi
        o.update(mode="bw", threshold=int(min(230, max(25, thr))), invert=bool(invert), remove_bg=True,
                 speckle=speck * (1 if kind == "line" else 2),
                 alphamax=0.6 if kind == "line" else 1.0, opttol=0.15 if kind == "line" else 0.2,
                 denoise=0 if kind == "line" else 3,
                 upscale_to=2500 if long_side < 2500 else 0, max_side=6000)
    elif kind == "logo":
        o.update(mode="color", colors=max(2, min(12, n_sig)), palette="",
                 remove_bg=bool(transparent_share > 0.01 or border_uniform > 0.9),
                 speckle=speck * 2, denoise=3 if fmt in ("JPEG", "JPG", "WEBP") else 0,
                 upscale_to=2000 if long_side < 2000 else 0, max_side=5000, length=4.0)
    elif kind == "illustration":
        o.update(mode="color", colors=max(8, min(40, n_sig + 4, k97 + 2)), palette="",
                 remove_bg=bool(transparent_share > 0.01 or border_uniform > 0.97),
                 speckle=speck * 2, denoise=3 if fmt in ("JPEG", "JPG", "WEBP") else 0,
                 upscale_to=1600 if long_side < 1600 else 0, max_side=4000, length=4.0)
    else:  # photo
        o.update(mode="color", colors=32, palette="", remove_bg=False, speckle=max(8, speck * 3),
                 denoise=3, upscale_to=0, max_side=1600, length=5.0)

    names = {"bw": "ČB znak / sken", "line": "ČB črtna risba", "logo": "logotip",
             "illustration": "ilustracija", "photo": "fotografija"}
    parts = [names[kind]]
    if o["mode"] == "color":
        parts.append(f"{o['colors']} barv")
    else:
        parts.append(f"prag {o['threshold']}" + (", obrnjeno" if o.get("invert") else ""))
    if o.get("remove_bg"):
        parts.append("brez ozadja")
    info = {"kind": kind, "label": names[kind], "summary": " · ".join(parts),
            "metrics": {"grayish": round(grayish, 3), "bimodal": round(bimodal, 3), "k97": k97,
                        "n_sig": n_sig, "gradient": round(gradient, 3),
                        "border_uniform": round(border_uniform, 3), "format": fmt}}
    return o, info


def resolve_opts(src, opts: dict) -> tuple[dict, dict | None]:
    """Če je vklopljeno samodejno, prepiše ključe AUTO_KEYS z nastavitvami za to sliko."""
    if not opts.get("auto"):
        return opts, None
    found, info = analyze_image(src)
    o = dict(opts)
    o.update({k: v for k, v in found.items() if k in AUTO_KEYS})
    return o, info


def output_path_for(src: Path, root: Path | None, out_dir: str | None) -> Path:
    if out_dir:
        rel = src.relative_to(root).parent if root and src.is_relative_to(root) else Path()
        return Path(out_dir) / rel / (src.stem + ".svg")
    return src.parent / "svg" / (src.stem + ".svg")


def unique_path(p: Path) -> Path:
    if not p.exists():
        return p
    i = 2
    while True:
        q = p.with_name(f"{p.stem}_{i}{p.suffix}")
        if not q.exists():
            return q
        i += 1


def convert_file_job(src: str, dst: str, opts: dict, conflict: str) -> dict:
    """Delovna funkcija za paketno obdelavo (teče v ločenem procesu)."""
    srcp, dstp = Path(src), Path(dst)
    try:
        if dstp.exists():
            if conflict == "skip":
                return {"src": src, "dst": dst, "status": "preskočeno"}
            if conflict == "rename":
                dstp = unique_path(dstp)
        o, info = resolve_opts(srcp, opts)
        svg, st = convert_image(srcp, o)
        if info:
            st["auto"] = info["summary"]
        dstp.parent.mkdir(parents=True, exist_ok=True)
        tmp = dstp.with_suffix(".svg.tmp")
        tmp.write_text(svg, encoding="utf-8")
        os.replace(tmp, dstp)
        st.update(src=src, dst=str(dstp), status="OK")
        return st
    except Exception as e:  # noqa: BLE001
        return {"src": src, "dst": dst, "status": "napaka", "error": f"{type(e).__name__}: {e}"}


def collect_images(paths, recursive=True):
    """Vrne seznam (datoteka, koren) za vse slike v podanih poteh."""
    out = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            it = p.rglob("*") if recursive else p.glob("*")
            for f in sorted(it):
                if f.is_file() and f.suffix.lower() in IMAGE_EXT and "/svg/" not in f.as_posix():
                    out.append((f, p))
        elif p.is_file() and p.suffix.lower() in IMAGE_EXT:
            out.append((p, None))
    return out


def load_settings() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_settings(data: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# Ukazna vrstica
# --------------------------------------------------------------------------
def cli(argv) -> int:
    from concurrent.futures import ProcessPoolExecutor, as_completed
    import multiprocessing as mp

    ap = argparse.ArgumentParser(prog="vektorizator", description="Paketna pretvorba JPG/PNG v SVG.")
    ap.add_argument("vhodi", nargs="+", help="datoteke ali mape")
    ap.add_argument("-o", "--izhod", help="izhodna mapa (privzeto: podmapa svg/ poleg izvirnika)")
    ap.add_argument("-p", "--preset", choices=["auto"] + list(PRESETS),
                    help="prednastavitev; privzeto 'auto' = samodejna prepoznava za vsako sliko")
    ap.add_argument("-r", "--rekurzivno", action="store_true", help="vključi podmape")
    ap.add_argument("-j", "--procesi", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--obstojece", choices=["overwrite", "skip", "rename"], default="overwrite")
    ap.add_argument("--bw", action="store_true", help="črno-beli način")
    ap.add_argument("--barve", type=int, help="število barv (0 = brez redukcije)")
    ap.add_argument("--paleta", help='fiksna paleta, npr. "#000000,#e30613"')
    ap.add_argument("--prag", type=int, help="prag za ČB (0–255)")
    ap.add_argument("--brez-ozadja", action="store_true", help="odstrani ozadje")
    ap.add_argument("--madezi", type=int, help="odstrani madeže manjše od N px")
    ap.add_argument("--mm", type=float, metavar="DPI", help="velikost SVG v mm pri danem DPI")
    ap.add_argument("--motor-bw", choices=["potrace", "vtracer"])
    ap.add_argument("--obrni-ploskve", choices=["luknje", "vse"],
                    help="luknje = notranje maske postanejo ploskve; vse = negativ cele slike")
    ap.add_argument("--barva-obrata", help="barva obrnjenih ploskev (privzeto barva okoliške ploskve)")
    a = ap.parse_args(argv)

    opts = dict(DEFAULTS)
    if a.preset and a.preset != "auto":
        opts.update(PRESETS[a.preset])
    else:
        opts["auto"] = True
        # ročno podane zastavice imajo prednost pred samodejnim
        if any(x is not None and x is not False for x in (a.bw, a.barve, a.paleta, a.prag, a.madezi)):
            opts["auto"] = False
    if a.bw: opts["mode"] = "bw"
    if a.barve is not None: opts["colors"] = a.barve
    if a.paleta: opts["palette"] = a.paleta
    if a.prag is not None: opts["threshold"] = a.prag
    if a.brez_ozadja: opts["remove_bg"] = True
    if a.madezi is not None: opts["speckle"] = a.madezi
    if a.mm: opts["unit"], opts["dpi"] = "mm", a.mm
    if a.motor_bw: opts["engine_bw"] = a.motor_bw
    if a.obrni_ploskve: opts["invert_shapes"] = {"luknje": "holes", "vse": "all"}[a.obrni_ploskve]
    if a.barva_obrata: opts["invert_fill"] = a.barva_obrata

    files = collect_images(a.vhodi, a.rekurzivno)
    if not files:
        print("Ni slik za pretvorbo.")
        return 1
    jobs = [(str(f), str(output_path_for(f, root, a.izhod))) for f, root in files]
    ok = err = 0
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=a.procesi, mp_context=mp.get_context("spawn")) as ex:
        futs = [ex.submit(convert_file_job, s, d, opts, a.obstojece) for s, d in jobs]
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            if r["status"] == "napaka":
                err += 1
                print(f"[{i}/{len(jobs)}] NAPAKA {r['src']}: {r.get('error')}")
            else:
                ok += 1
                extra = f"{r.get('paths', '')} poti, {len(r.get('colors', []))} barv, {r.get('bytes', 0)//1024} KB" if r["status"] == "OK" else ""
                if r.get("auto"):
                    extra += f"  [{r['auto']}]"
                print(f"[{i}/{len(jobs)}] {r['status']}  {r['dst']}  {extra}")
    print(f"Končano: {ok} uspešno, {err} napak, {time.time() - t0:.1f} s")
    return 0 if err == 0 else 2


# --------------------------------------------------------------------------
# Grafični vmesnik
# --------------------------------------------------------------------------
def render_svg_png(svg: str, max_w: int, max_h: int) -> "Image.Image | None":
    """Rasterizira SVG za predogled (rsvg-convert ali cairosvg)."""
    try:
        import cairosvg  # type: ignore
        png = cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=max_w)
        return Image.open(io.BytesIO(png)).convert("RGBA")
    except Exception:  # noqa: BLE001
        pass
    exe = shutil.which("rsvg-convert")
    if exe:
        try:
            r = subprocess.run([exe, "-w", str(max_w), "-h", str(max_h), "-a", "-f", "png"],
                               input=svg.encode("utf-8"), capture_output=True, timeout=60)
            if r.returncode == 0 and r.stdout:
                return Image.open(io.BytesIO(r.stdout)).convert("RGBA")
        except Exception:  # noqa: BLE001
            pass
    return None


def checker(size, sq=10):
    w, h = size
    img = Image.new("RGB", size, (255, 255, 255))
    px = img.load()
    for y in range(h):
        for x in range(w):
            if ((x // sq) + (y // sq)) % 2:
                px[x, y] = (228, 230, 234)
    return img


def run_gui():
    import threading
    import queue
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from PIL import ImageTk

    try:  # povleci in spusti (pip install tkinterdnd2)
        from tkinterdnd2 import TkinterDnD, DND_FILES  # type: ignore
        root = TkinterDnD.Tk()
        dnd_ok = True
    except Exception:  # noqa: BLE001
        root = tk.Tk()
        DND_FILES, dnd_ok = None, False
    root.title(f"{APP_NAME} — JPG/PNG v SVG")
    root.geometry("1360x840")
    root.minsize(1000, 640)
    style = ttk.Style(root)
    for th in ("clam", "alt", "default"):
        if th in style.theme_names():
            style.theme_use(th)
            break
    style.configure("Head.TLabel", font=("TkDefaultFont", 10, "bold"))
    style.configure("Big.TButton", padding=(14, 6))
    style.configure("Treeview", rowheight=22)

    saved = load_settings()
    V: dict[str, tk.Variable] = {}
    for k, v in DEFAULTS.items():
        val = saved.get("opts", {}).get(k, v)
        if isinstance(v, bool):
            V[k] = tk.BooleanVar(value=bool(val))
        elif isinstance(v, int):
            V[k] = tk.IntVar(value=int(val))
        elif isinstance(v, float):
            V[k] = tk.DoubleVar(value=float(val))
        else:
            V[k] = tk.StringVar(value=str(val))
    preset_var = tk.StringVar(value=saved.get("preset", AUTO))
    out_mode = tk.StringVar(value=saved.get("out_mode", "beside"))
    out_dir = tk.StringVar(value=saved.get("out_dir", ""))
    conflict = tk.StringVar(value=saved.get("conflict", "overwrite"))
    recursive = tk.BooleanVar(value=saved.get("recursive", True))
    workers = tk.IntVar(value=saved.get("workers", max(1, (os.cpu_count() or 2) - 1)))

    def get_opts() -> dict:
        o = {}
        for k, var in V.items():
            try:
                o[k] = var.get()
            except tk.TclError:
                o[k] = DEFAULTS[k]
        o["auto"] = preset_var.get() == AUTO
        return o

    files: dict[str, tuple[Path, Path | None]] = {}  # iid -> (pot, koren)

    # ---------------- razporeditev ----------------
    toolbar = ttk.Frame(root, padding=(8, 6))
    toolbar.pack(fill="x")
    body = ttk.PanedWindow(root, orient="horizontal")
    body.pack(fill="both", expand=True, padx=8)
    bottom = ttk.Frame(root, padding=(8, 6))
    bottom.pack(fill="x")

    # levo: seznam datotek
    left = ttk.Frame(body)
    body.add(left, weight=2)
    tree = ttk.Treeview(left, columns=("vrsta", "stanje", "info"), show="tree headings", selectmode="extended")
    tree.heading("#0", text="Datoteka")
    tree.heading("vrsta", text="Prepoznano")
    tree.heading("stanje", text="Stanje")
    tree.heading("info", text="Rezultat")
    tree.column("#0", width=150, minwidth=100)
    tree.column("vrsta", width=110, minwidth=70)
    tree.column("stanje", width=70, minwidth=60, anchor="center")
    tree.column("info", width=170, minwidth=80)
    sb = ttk.Scrollbar(left, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="left", fill="y")
    tree.tag_configure("err", foreground="#b00020")
    tree.tag_configure("ok", foreground="#0a6b2f")

    # sredina: predogled
    mid = ttk.Frame(body)
    body.add(mid, weight=5)
    pv_head = ttk.Frame(mid)
    pv_head.pack(fill="x", pady=(0, 4))
    pv_name = ttk.Label(pv_head, text="", style="Head.TLabel")
    pv_name.pack(side="left")
    pv_stats = ttk.Label(pv_head, text="Izberi datoteko za predogled.")
    pv_stats.pack(side="right")
    pv_area = ttk.Frame(mid)
    pv_area.pack(fill="both", expand=True)
    pv_area.columnconfigure(0, weight=1, uniform="pv")
    pv_area.columnconfigure(1, weight=1, uniform="pv")
    pv_area.rowconfigure(1, weight=1)
    ttk.Label(pv_area, text="Izvirnik").grid(row=0, column=0, sticky="w")
    ttk.Label(pv_area, text="SVG (rezultat)").grid(row=0, column=1, sticky="w")
    cv_src = tk.Canvas(pv_area, bg="#f3f4f6", highlightthickness=1, highlightbackground="#cfd3da")
    cv_svg = tk.Canvas(pv_area, bg="#f3f4f6", highlightthickness=1, highlightbackground="#cfd3da")
    cv_src.grid(row=1, column=0, sticky="nsew", padx=(0, 4))
    cv_svg.grid(row=1, column=1, sticky="nsew", padx=(4, 0))
    pv_foot = ttk.Frame(mid)
    pv_foot.pack(fill="x", pady=(6, 0))
    ttk.Label(pv_foot, text="Barve:").pack(side="left")
    swatches = ttk.Frame(pv_foot)
    swatches.pack(side="left", padx=6)
    zoom = tk.StringVar(value="Celota")
    ttk.Label(pv_foot, text="Povečava:").pack(side="right", padx=(8, 2))
    zoom_cb = ttk.Combobox(pv_foot, textvariable=zoom, values=["Celota", "200 % (sredina)", "400 % (sredina)"],
                           width=16, state="readonly")
    zoom_cb.pack(side="right")
    btn_open = ttk.Button(pv_foot, text="Odpri SVG v pregledovalniku")
    btn_open.pack(side="right", padx=8)

    # desno: nastavitve
    right_outer = ttk.Frame(body)
    body.add(right_outer, weight=2)
    sc = tk.Canvas(right_outer, highlightthickness=0, width=380)
    sc_sb = ttk.Scrollbar(right_outer, orient="vertical", command=sc.yview)
    right = ttk.Frame(sc, padding=(8, 0, 12, 8))
    right.bind("<Configure>", lambda e: sc.configure(scrollregion=sc.bbox("all")))
    win_id = sc.create_window((0, 0), window=right, anchor="nw")
    sc.bind("<Configure>", lambda e: sc.itemconfigure(win_id, width=e.width))
    sc.configure(yscrollcommand=sc_sb.set)
    sc.pack(side="left", fill="both", expand=True)
    sc_sb.pack(side="left", fill="y")

    def _wheel(e):
        if str(e.widget).startswith(str(sc)):
            sc.yview_scroll(-1 if (e.num == 4 or getattr(e, "delta", 0) > 0) else 1, "units")
    root.bind_all("<Button-4>", _wheel)
    root.bind_all("<Button-5>", _wheel)
    root.bind_all("<MouseWheel>", _wheel)

    row = [0]

    def section(title):
        ttk.Separator(right).grid(row=row[0], column=0, columnspan=2, sticky="ew", pady=(10, 4))
        row[0] += 1
        ttk.Label(right, text=title, style="Head.TLabel").grid(row=row[0], column=0, columnspan=2, sticky="w")
        row[0] += 1

    def add(label, widget_factory, tip=None):
        lab = ttk.Label(right, text=label)
        lab.grid(row=row[0], column=0, sticky="w", pady=2)
        w = widget_factory(right)
        w.grid(row=row[0], column=1, sticky="ew", pady=2, padx=(6, 0))
        row[0] += 1
        if tip:
            ttk.Label(right, text=tip, foreground="#6b7280", wraplength=340, justify="left").grid(
                row=row[0], column=0, columnspan=2, sticky="w")
            row[0] += 1
        return w

    def scale(var, lo, hi, res=1, fmt="{:.0f}"):
        def f(parent):
            fr = ttk.Frame(parent)
            lbl = ttk.Label(fr, width=5, anchor="e")
            def upd(*_):
                try:
                    lbl.config(text=fmt.format(var.get()))
                except tk.TclError:
                    pass
            s = ttk.Scale(fr, from_=lo, to=hi, variable=var, command=lambda v: (var.set(round(float(v) / res) * res), upd()))
            s.pack(side="left", fill="x", expand=True)
            lbl.pack(side="left")
            var.trace_add("write", upd)
            upd()
            return fr
        return f

    right.columnconfigure(1, weight=1)
    ttk.Label(right, text="Prednastavitev", style="Head.TLabel").grid(row=row[0], column=0, columnspan=2, sticky="w", pady=(4, 0))
    row[0] += 1
    preset_cb = ttk.Combobox(right, textvariable=preset_var, values=[AUTO] + list(PRESETS) + ["Po meri"], state="readonly")
    preset_cb.grid(row=row[0], column=0, columnspan=2, sticky="ew", pady=2)
    row[0] += 1
    auto_lbl = ttk.Label(right, text="", foreground="#0a5c8a", wraplength=340, justify="left")
    auto_lbl.grid(row=row[0], column=0, columnspan=2, sticky="w")
    row[0] += 1

    section("Način")
    def mode_w(p):
        fr = ttk.Frame(p)
        ttk.Radiobutton(fr, text="Barvno", variable=V["mode"], value="color").pack(side="left")
        ttk.Radiobutton(fr, text="Črno-belo", variable=V["mode"], value="bw").pack(side="left", padx=8)
        return fr
    add("Način", mode_w)

    section("Barve")
    color_rows_start = row[0]
    add("Število barv", lambda p: ttk.Spinbox(p, from_=0, to=64, textvariable=V["colors"], width=6),
        "0 = brez redukcije (VTracer sam določi barve).")
    add("Fiksna paleta", lambda p: ttk.Entry(p, textvariable=V["palette"]),
        "Npr. #000000, #e30613 — vse se preslika na te barve (spot barve).")
    add("Toleranca ozadja", scale(V["bg_tol"], 0, 120), "Velja, kadar je redukcija barv izklopljena.")

    section("Črno-belo")
    add("Motor", lambda p: ttk.Combobox(p, textvariable=V["engine_bw"], values=["potrace", "vtracer"], state="readonly", width=10),
        None if have_potrace() else "potrace ni nameščen (sudo apt install potrace) — uporabi se VTracer.")
    add("Prag", scale(V["threshold"], 1, 254))
    add("Obrni (svetlo na temnem)", lambda p: ttk.Checkbutton(p, variable=V["invert"]))
    add("Barva polnila", lambda p: ttk.Entry(p, textvariable=V["fill"], width=10))
    add("Gladkost (potrace)", scale(V["alphamax"], 0.0, 1.33, 0.01, "{:.2f}"), "0 = ostri vogali, 1.33 = zelo zaobljeno.")
    add("Optimizacija krivulj", scale(V["opttol"], 0.0, 1.0, 0.05, "{:.2f}"))

    section("Skupno")
    add("Odstrani ozadje", lambda p: ttk.Checkbutton(p, variable=V["remove_bg"]),
        "Barva roba slike postane prosojna.")
    add("Odstrani madeže (px)", scale(V["speckle"], 0, 64))
    add("Odstrani šum JPEG", lambda p: ttk.Combobox(p, textvariable=V["denoise"], values=[0, 3, 5], state="readonly", width=6),
        "Mediani filter: 0 = ne, 3 = rahlo, 5 = močno.")
    add("Povečaj majhne do (px)", lambda p: ttk.Spinbox(p, from_=0, to=6000, increment=250, textvariable=V["upscale_to"], width=7),
        "Gladkejši robovi pri majhnih slikah. 0 = ne povečuj (največ 4×).")
    add("Največja obdelava (px)", lambda p: ttk.Spinbox(p, from_=500, to=12000, increment=500, textvariable=V["max_side"], width=7))

    section("Obrni ploskve")
    inv_map = {"Ne": "off", "Notranje luknje / maske": "holes", "Celotna slika (negativ)": "all"}
    inv_lbl = tk.StringVar(value={v: k for k, v in inv_map.items()}.get(V["invert_shapes"].get(), "Ne"))
    inv_lbl.trace_add("write", lambda *_: V["invert_shapes"].set(inv_map.get(inv_lbl.get(), "off")))
    V["invert_shapes"].trace_add("write", lambda *_: inv_lbl.get() != {v: k for k, v in inv_map.items()}.get(
        V["invert_shapes"].get()) and inv_lbl.set({v: k for k, v in inv_map.items()}.get(V["invert_shapes"].get(), "Ne")))
    add("Obrat", lambda p: ttk.Combobox(p, textvariable=inv_lbl, values=list(inv_map), state="readonly"),
        "Luknje in maske v ploskvah postanejo polne ploskve, ploskve pa prosojne. "
        "»Celotna slika« obrne vse, tudi zunanji rob.")
    add("Barva obrnjenih ploskev", lambda p: ttk.Entry(p, textvariable=V["invert_fill"], width=10),
        "Prazno = barva okoliške ploskve.")

    section("Krivulje (VTracer)")
    def curve_w(p):
        fr = ttk.Frame(p)
        ttk.Radiobutton(fr, text="Krivulje", variable=V["curve"], value="spline").pack(side="left")
        ttk.Radiobutton(fr, text="Poligoni", variable=V["curve"], value="polygon").pack(side="left", padx=8)
        return fr
    add("Oblika", curve_w)
    add("Prag vogalov (°)", scale(V["corner"], 0, 180), "Manj = več ostrih vogalov.")
    add("Dolžina segmenta", scale(V["length"], 3.5, 10.0, 0.5, "{:.1f}"), "Več = bolj gladko, manj podrobnosti.")
    add("Spajanje (°)", scale(V["splice"], 0, 180))
    add("Decimalke koordinat", lambda p: ttk.Spinbox(p, from_=0, to=4, textvariable=V["precision"], width=5))

    section("Velikost SVG")
    def unit_w(p):
        fr = ttk.Frame(p)
        ttk.Radiobutton(fr, text="px", variable=V["unit"], value="px").pack(side="left")
        ttk.Radiobutton(fr, text="mm pri", variable=V["unit"], value="mm").pack(side="left", padx=(8, 2))
        ttk.Spinbox(fr, from_=36, to=2400, increment=50, textvariable=V["dpi"], width=6).pack(side="left")
        ttk.Label(fr, text="DPI").pack(side="left", padx=2)
        return fr
    add("Enota", unit_w)

    # ---------------- spodnja vrstica ----------------
    of = ttk.Frame(bottom)
    of.pack(fill="x")
    ttk.Label(of, text="Izhod:").pack(side="left")
    ttk.Radiobutton(of, text="poleg izvirnika (podmapa svg/)", variable=out_mode, value="beside").pack(side="left", padx=6)
    ttk.Radiobutton(of, text="v mapo:", variable=out_mode, value="dir").pack(side="left")
    out_entry = ttk.Entry(of, textvariable=out_dir, width=40)
    out_entry.pack(side="left", padx=4, fill="x", expand=True)

    def pick_out():
        d = filedialog.askdirectory(title="Izhodna mapa", initialdir=out_dir.get() or str(Path.home()))
        if d:
            out_dir.set(d)
            out_mode.set("dir")
    ttk.Button(of, text="…", width=3, command=pick_out).pack(side="left")
    ttk.Label(of, text="  Če SVG obstaja:").pack(side="left")
    conflict_map = {"prepiši": "overwrite", "preskoči": "skip", "novo ime": "rename"}
    conflict_lbl = tk.StringVar(value={v: k for k, v in conflict_map.items()}.get(conflict.get(), "prepiši"))
    ttk.Combobox(of, textvariable=conflict_lbl, values=list(conflict_map), state="readonly", width=9).pack(side="left", padx=4)
    ttk.Label(of, text="  Procesi:").pack(side="left")
    ttk.Spinbox(of, from_=1, to=max(1, os.cpu_count() or 1), textvariable=workers, width=4).pack(side="left", padx=4)

    rf = ttk.Frame(bottom)
    rf.pack(fill="x", pady=(6, 0))
    progress = ttk.Progressbar(rf, mode="determinate")
    progress.pack(side="left", fill="x", expand=True)
    status = ttk.Label(rf, text="Pripravljen.", width=46)
    status.pack(side="left", padx=8)
    btn_cancel = ttk.Button(rf, text="Prekliči", state="disabled")
    btn_cancel.pack(side="right")
    btn_run = ttk.Button(rf, text="Pretvori vse", style="Big.TButton")
    btn_run.pack(side="right", padx=6)
    btn_run_sel = ttk.Button(rf, text="Pretvori izbrane")
    btn_run_sel.pack(side="right")

    # ---------------- namig za prazen seznam ----------------
    hint = tk.Label(left, text=("Povleci slike ali mape sem\n\nali uporabi »Dodaj slike« / »Dodaj mapo«"
                                if dnd_ok else "Uporabi »Dodaj slike« / »Dodaj mapo«\n\n"
                                "(za povleci-in-spusti: pip install tkinterdnd2)"),
                    fg="#6b7280", bg="white", justify="center")

    def update_hint():
        if files:
            hint.place_forget()
        else:
            hint.place(relx=0.5, rely=0.5, anchor="center")

    # ---------------- samodejna prepoznava v ozadju ----------------
    ui_q: "queue.Queue" = queue.Queue()
    analysis_cache: dict = {}
    analyze_q: "queue.Queue" = queue.Queue()

    def analysis_for(f: Path):
        try:
            key = (str(f), f.stat().st_mtime)
        except OSError:
            key = (str(f), 0)
        if key not in analysis_cache:
            analysis_cache[key] = analyze_image(f)
        return analysis_cache[key]

    def resolve_cached(f, opts):
        found, info = analysis_for(Path(f))
        o = dict(opts)
        o.update({k: v for k, v in found.items() if k in AUTO_KEYS})
        return o, info

    def analyzer():
        while True:
            iid, f = analyze_q.get()
            try:
                _, info = analysis_for(f)
                ui_q.put(("kind", iid, info["summary"]))
            except Exception as e:  # noqa: BLE001
                ui_q.put(("kind", iid, f"? ({type(e).__name__})"))
    threading.Thread(target=analyzer, daemon=True).start()

    # ---------------- datoteke ----------------
    def add_paths(paths, rec=None):
        rec = recursive.get() if rec is None else rec
        n = 0
        known = {str(p) for p, _ in files.values()}
        for f, rt in collect_images(paths, rec):
            if str(f) in known:
                continue
            label = str(f.relative_to(rt)) if rt else f.name
            iid = tree.insert("", "end", text=label, values=("…", "", ""))
            files[iid] = (f, rt)
            known.add(str(f))
            analyze_q.put((iid, f))
            n += 1
        update_hint()
        status.config(text=f"Dodanih {n} slik, skupaj {len(files)}.")
        if n and not tree.selection():
            first = tree.get_children()[0]
            tree.selection_set(first)
            tree.focus(first)

    def add_files():
        fs = filedialog.askopenfilenames(title="Izberi slike", filetypes=[
            ("Slike", "*.jpg *.jpeg *.png *.JPG *.JPEG *.PNG *.tif *.tiff *.bmp *.webp"), ("Vse", "*")])
        if fs:
            add_paths(fs)

    def add_folder():
        d = filedialog.askdirectory(title="Izberi mapo s slikami")
        if d:
            add_paths([d])

    def remove_sel():
        for iid in tree.selection():
            tree.delete(iid)
            files.pop(iid, None)
        update_hint()

    def clear_all():
        for iid in tree.get_children():
            tree.delete(iid)
        files.clear()
        cv_src.delete("all")
        cv_svg.delete("all")
        update_hint()

    ttk.Button(toolbar, text="Dodaj slike…", command=add_files).pack(side="left")
    ttk.Button(toolbar, text="Dodaj mapo…", command=add_folder).pack(side="left", padx=4)
    ttk.Checkbutton(toolbar, text="vključno s podmapami", variable=recursive).pack(side="left", padx=4)
    ttk.Button(toolbar, text="Odstrani izbrane", command=remove_sel).pack(side="left", padx=(16, 4))
    ttk.Button(toolbar, text="Počisti seznam", command=clear_all).pack(side="left")
    eng = []
    eng.append("VTracer " + (getattr(vtracer, "__version__", "") or "OK") if vtracer else "VTracer MANJKA")
    eng.append("potrace OK" if have_potrace() else "potrace ni nameščen")
    eng.append("povleci-in-spusti OK" if dnd_ok else "povleci-in-spusti: pip install tkinterdnd2")
    eng.append("predogled OK" if (shutil.which("rsvg-convert") or _has_cairosvg()) else "predogled: namesti librsvg2-bin")
    ttk.Label(toolbar, text="  ·  ".join(eng), foreground="#6b7280").pack(side="right")

    tree.bind("<Delete>", lambda e: remove_sel())

    # ---------------- predogled ----------------
    pv_state = {"job": 0, "after": None, "svg": None, "src": None, "img_src": None, "img_svg": None}

    def fit(img: Image.Image, cw, ch, zoom_mode):
        if zoom_mode.startswith("200") or zoom_mode.startswith("400"):
            k = 2 if zoom_mode.startswith("200") else 4
            # izsek sredine pri izbrani povečavi glede na "celoto"
            base = min(cw / img.width, ch / img.height, 1e9)
            scale_f = base * k
            vw, vh = cw / scale_f, ch / scale_f
            cx, cy = img.width / 2, img.height / 2
            box = (int(max(0, cx - vw / 2)), int(max(0, cy - vh / 2)),
                   int(min(img.width, cx + vw / 2)), int(min(img.height, cy + vh / 2)))
            img = img.crop(box)
        r = min(cw / img.width, ch / img.height)
        return img.resize((max(1, int(img.width * r)), max(1, int(img.height * r))),
                          Image.NEAREST if r > 2 else Image.LANCZOS)

    def show(canvas, img, key):
        canvas.delete("all")
        if img is None:
            canvas.create_text(canvas.winfo_width() // 2, canvas.winfo_height() // 2,
                               text="Predogled ni na voljo.\nNamesti: sudo apt install librsvg2-bin",
                               fill="#6b7280", justify="center")
            return
        cw, ch = max(50, canvas.winfo_width() - 8), max(50, canvas.winfo_height() - 8)
        f = fit(img, cw, ch, zoom.get())
        bg = checker(f.size)
        bg.paste(f, mask=f.getchannel("A") if f.mode == "RGBA" else None)
        tkimg = ImageTk.PhotoImage(bg)
        pv_state[key] = tkimg
        canvas.create_image(canvas.winfo_width() // 2, canvas.winfo_height() // 2, image=tkimg)

    def draw_swatches(colors):
        for wdg in swatches.winfo_children():
            wdg.destroy()
        for c in colors[:24]:
            fr = tk.Frame(swatches, width=18, height=18, bg=c, highlightthickness=1, highlightbackground="#9ca3af")
            fr.pack(side="left", padx=1)
            fr.bind("<Enter>", lambda e, c=c: status.config(text=c))
        if len(colors) > 24:
            ttk.Label(swatches, text=f"+{len(colors) - 24}").pack(side="left", padx=4)

    def current_file():
        sel = tree.focus() or (tree.selection()[0] if tree.selection() else None)
        return files.get(sel, (None, None))[0] if sel else None

    def schedule_preview(*_):
        if pv_state["after"]:
            root.after_cancel(pv_state["after"])
        pv_state["after"] = root.after(450, start_preview)

    def start_preview():
        pv_state["after"] = None
        f = current_file()
        if not f:
            return
        pv_state["job"] += 1
        job = pv_state["job"]
        opts = get_opts()
        pv_stats.config(text="Obdelujem predogled …")
        pv_name.config(text=f.name)
        cw = max(200, cv_svg.winfo_width())
        ch = max(200, cv_svg.winfo_height())
        zk = 4 if zoom.get().startswith("400") else 2 if zoom.get().startswith("200") else 1

        def work():
            try:
                src = Image.open(f)
                src = ImageOps.exif_transpose(src).convert("RGBA")
                o, info = opts, None
                if opts.get("auto"):
                    o, info = resolve_cached(f, opts)
                svg, st = convert_image(f, o)
                png = render_svg_png(svg, cw * zk, ch * zk)
                ui_q.put(("preview", job, src, png, svg, st, None, o if info else None, info))
            except Exception as e:  # noqa: BLE001
                ui_q.put(("preview", job, None, None, None, None, f"{type(e).__name__}: {e}", None, None))
        threading.Thread(target=work, daemon=True).start()

    def redraw_preview(*_):
        if pv_state["src"] is not None:
            show(cv_src, pv_state["src"], "img_src")
            show(cv_svg, pv_state["png"], "img_svg")

    tree.bind("<<TreeviewSelect>>", lambda e: schedule_preview())
    def on_var_change(*_):
        if applying["on"]:
            return
        mark_custom()
        schedule_preview()
    for var in V.values():
        var.trace_add("write", on_var_change)
    zoom_cb.bind("<<ComboboxSelected>>", lambda e: schedule_preview())
    cv_svg.bind("<Configure>", lambda e: redraw_preview())

    applying = {"on": False}

    def mark_custom():
        if not applying["on"] and preset_var.get() != "Po meri":
            preset_var.set("Po meri")

    def apply_preset(*_):
        p = PRESETS.get(preset_var.get())
        if not p:
            if preset_var.get() == AUTO:
                auto_lbl.config(text="Nastavitve se določijo za vsako sliko posebej.")
                schedule_preview()
            return
        auto_lbl.config(text="")
        applying["on"] = True
        try:
            for k, v in p.items():
                V[k].set(v)
        finally:
            applying["on"] = False
        schedule_preview()
    preset_cb.bind("<<ComboboxSelected>>", apply_preset)

    def open_svg():
        if not pv_state.get("svg"):
            return
        f = current_file()
        tmp = Path(tempfile.gettempdir()) / f"predogled_{(f.stem if f else 'svg')}.svg"
        tmp.write_text(pv_state["svg"], encoding="utf-8")
        try:
            subprocess.Popen(["xdg-open", str(tmp)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(APP_NAME, f"Ne morem odpreti: {e}")
    btn_open.config(command=open_svg)

    # ---------------- paketna obdelava ----------------
    batch = {"ex": None, "futs": {}, "total": 0, "done": 0, "ok": 0, "err": 0, "t0": 0, "cancel": False}

    def set_running(on):
        btn_run.config(state="disabled" if on else "normal")
        btn_run_sel.config(state="disabled" if on else "normal")
        btn_cancel.config(state="normal" if on else "disabled")

    def run(selected_only=False):
        iids = list(tree.selection()) if selected_only else list(tree.get_children())
        iids = [i for i in iids if i in files]
        if not iids:
            messagebox.showinfo(APP_NAME, "Ni slik. Dodaj datoteke ali mapo.")
            return
        od = out_dir.get().strip() if out_mode.get() == "dir" else None
        if out_mode.get() == "dir" and not od:
            messagebox.showwarning(APP_NAME, "Izberi izhodno mapo.")
            return
        opts = get_opts()
        persist()
        ex = ProcessPoolExecutor(max_workers=max(1, workers.get()), mp_context=mp.get_context("spawn"))
        batch.update(ex=ex, futs={}, total=len(iids), done=0, ok=0, err=0, t0=time.time(), cancel=False)
        progress.config(maximum=len(iids), value=0)
        set_running(True)
        cmode = conflict_map.get(conflict_lbl.get(), "overwrite")
        for iid in iids:
            f, rt = files[iid]
            dst = output_path_for(f, rt, od)
            tree.set(iid, "stanje", "v vrsti")
            tree.set(iid, "info", "")
            tree.item(iid, tags=())
            fut = ex.submit(convert_file_job, str(f), str(dst), opts, cmode)
            batch["futs"][fut] = iid
        status.config(text=f"Obdelujem 0 / {len(iids)} …")
        root.after(150, poll_batch)

    def poll_batch():
        if not batch["futs"]:
            return
        for fut in [f for f in batch["futs"] if f.done()]:
            iid = batch["futs"].pop(fut)
            batch["done"] += 1
            if fut.cancelled():
                r = {"status": "preklicano"}
            else:
                try:
                    r = fut.result()
                except Exception as e:  # noqa: BLE001
                    r = {"status": "napaka", "error": str(e)}
            if not tree.exists(iid):
                continue
            tree.set(iid, "stanje", r["status"])
            if r.get("auto"):
                tree.set(iid, "vrsta", r["auto"])
            if r["status"] == "OK":
                batch["ok"] += 1
                tree.set(iid, "info", f"{r['paths']} poti · {len(r['colors'])} barv · {r['bytes'] // 1024} KB")
                tree.item(iid, tags=("ok",))
            elif r["status"] == "napaka":
                batch["err"] += 1
                tree.set(iid, "info", r.get("error", ""))
                tree.item(iid, tags=("err",))
            else:
                tree.set(iid, "info", "")
        progress.config(value=batch["done"])
        el = time.time() - batch["t0"]
        status.config(text=f"Obdelujem {batch['done']} / {batch['total']}  ·  {el:.0f} s")
        if batch["futs"]:
            root.after(150, poll_batch)
        else:
            batch["ex"].shutdown(wait=False, cancel_futures=True)
            batch["ex"] = None
            set_running(False)
            msg = f"Končano: {batch['ok']} uspešno, {batch['err']} napak, {time.time() - batch['t0']:.1f} s."
            if batch["cancel"]:
                msg = "Preklicano. " + msg
            status.config(text=msg)

    def cancel():
        if batch["ex"]:
            batch["cancel"] = True
            for f in list(batch["futs"]):
                f.cancel()
            status.config(text="Preklicujem … (trenutne slike se še dokončajo)")

    btn_run.config(command=lambda: run(False))
    btn_run_sel.config(command=lambda: run(True))
    btn_cancel.config(command=cancel)

    # ---------------- vrsta sporočil iz niti ----------------
    def pump():
        try:
            while True:
                msg = ui_q.get_nowait()
                if msg[0] == "kind":
                    _, iid, summary = msg
                    if tree.exists(iid):
                        tree.set(iid, "vrsta", summary)
                    continue
                if msg[0] == "preview":
                    _, job, src, png, svg, st, err, auto_o, info = msg
                    if job != pv_state["job"]:
                        continue
                    if err:
                        pv_stats.config(text="Napaka: " + err)
                        continue
                    if auto_o and preset_var.get() == AUTO:
                        # prikaži, kaj je samodejno izbrano za to sliko
                        applying["on"] = True
                        try:
                            for k in AUTO_KEYS:
                                if k in auto_o and str(V[k].get()) != str(auto_o[k]):
                                    V[k].set(auto_o[k])
                        finally:
                            applying["on"] = False
                        auto_lbl.config(text="Prepoznano: " + info["summary"])
                    elif preset_var.get() != AUTO:
                        auto_lbl.config(text="")
                    pv_state.update(src=src, png=png, svg=svg)
                    redraw_preview()
                    tw, th = st["trace_size"]
                    pv_stats.config(text=(f"{st['size'][0]}×{st['size'][1]} px  ·  {st['paths']} poti  ·  "
                                          f"{len(st['colors'])} barv  ·  {st['bytes'] / 1024:.0f} KB  ·  "
                                          f"{st['seconds']:.2f} s  (obdelava {tw}×{th})"))
                    draw_swatches(st["colors"])
        except queue.Empty:
            pass
        root.after(80, pump)
    root.after(80, pump)

    # ---------------- shranjevanje nastavitev ----------------
    def persist():
        save_settings({
            "opts": get_opts(), "preset": preset_var.get(), "out_mode": out_mode.get(),
            "out_dir": out_dir.get(), "conflict": conflict_map.get(conflict_lbl.get(), "overwrite"),
            "recursive": recursive.get(), "workers": workers.get(),
        })

    def on_close():
        persist()
        if batch["ex"]:
            batch["ex"].shutdown(wait=False, cancel_futures=True)
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)

    # ---------------- povleci in spusti ----------------
    def on_drop(e):
        from urllib.parse import unquote, urlparse
        paths = []
        for item in root.tk.splitlist(e.data):
            if item.startswith("file://"):
                item = unquote(urlparse(item).path)
            paths.append(item)
        add_paths(paths)
        return e.action
    if dnd_ok:
        for wdg in (tree, cv_src, cv_svg, hint):
            try:
                wdg.drop_target_register(DND_FILES)
                wdg.dnd_bind("<<Drop>>", on_drop)
            except Exception:  # noqa: BLE001
                pass

    # argumenti ob zagonu (npr. iz upravitelja datotek)
    if len(sys.argv) > 1:
        root.after(200, lambda: add_paths(sys.argv[1:]))

    if "opts" not in saved:  # prvi zagon: uveljavi izbrano prednastavitev
        root.after(50, apply_preset)
    root.after(60, update_hint)

    def init_sashes():
        tot = body.winfo_width()
        if tot > 600:
            body.sashpos(0, int(tot * 0.32))
            body.sashpos(1, tot - 410)
    root.after(120, init_sashes)

    if vtracer is None:
        root.after(300, lambda: messagebox.showerror(APP_NAME, "Manjka VTracer.\n\npip install vtracer"))
    root.mainloop()


def _has_cairosvg() -> bool:
    try:
        import cairosvg  # type: ignore  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def main():
    args = sys.argv[1:]
    if args and args[0] == "--cli":
        sys.exit(cli(args[1:]))
    if "--gui" in args:
        sys.argv = [sys.argv[0]] + [a for a in args if a != "--gui"]
    elif args and not all(Path(a).exists() for a in args):
        sys.exit(cli(args))  # zastavice → ukazna vrstica
    run_gui()  # brez argumentov ali samo poti → grafični vmesnik


if __name__ == "__main__":
    main()
