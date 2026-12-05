"""Crop Skylit GEX/VEX screenshots to the strikes the reader will use, before it reads them.

An uncropped map (90+ strikes x 13-19 expiries) is too many cells for one answer: the reader falls back to three strike
bands, which is slow (an hour on Dec 3) and 3-4x the cost. The reader only copies strikes within window_pct of spot
(options_map.window_pct: the active zone + 20%, 5-10%), so cutting rows outside that window loses nothing it would use.

How it works (pure image work, no model call):
- the strike column's text lines give the row grid; the row with the white price box is spot;
- keep the title and the expiry header, and the rows within the window (+20% margin, at least 15 rows each side), using
  the ticker's strike step near spot (STEP, or GD_STRIKE_STEP_<TICKER>, else a guess from price);
- before cutting, rows outside the window that hold a colour-scale extreme (Skylit paints the largest positive cells
  yellow, the King with a star, and the largest negative dark purple) are kept if they lie within twice the window,
  and reported as a warning if further out;
- anything unexpected (no price box, odd layout) leaves the screenshot as it is, with a note.
"""
import math
import os
from pathlib import Path

STEP = {"SPX": 5, "SPXW": 5, "XSP": 1, "NDX": 10, "RUT": 5, "QQQ": 1, "SPY": 1, "IWM": 1, "DIA": 1, "AAPL": 2.5,
        "MSFT": 2.5, "NVDA": 2.5, "AMZN": 2.5, "AVGO": 2.5, "MU": 2.5, "AMD": 2.5, "TSLA": 2.5, "GOOGL": 2.5, "GOOG": 2.5,
        "META": 5, "SMH": 2.5, "VIX": 0.5}
YELLOW, PURPLE = (253, 231, 37), (68, 1, 84)


def step_for(sym, spot):
    env = os.environ.get(f"GD_STRIKE_STEP_{sym.upper()}")
    if env:
        return float(env)
    if sym.upper() in STEP:
        return STEP[sym.upper()]
    return 0.5 if spot < 25 else 1 if spot < 100 else 2.5 if spot < 500 else 5


def _lines(im, x0=4, x1=60, thr=90):
    px, (W, H) = im.load(), im.size
    on = [any(sum(px[x, y]) / 3 > thr for x in range(x0, min(x1, W))) for y in range(H)]
    out, y = [], 0
    while y < H:
        if on[y]:
            s = y
            while y < H and on[y]:
                y += 1
            out.append((s, y - 1))
        y += 1
    return out


def _white(px, l):
    n = sum(1 for y in range(l[0], l[1] + 1) for x in range(4, 58) if min(px[x, y]) > 235)
    return n / ((l[1] - l[0] + 1) * 54)


def _background(px, W, y0, y1):
    """The grid's most common colour (cells near zero)."""
    from collections import Counter
    c = Counter(px[x, y] for y in range(y0, y1, 7) for x in range(64, W, 7))
    return c.most_common(1)[0][0]


def _extreme(px, W, y0, y1, bg=None):
    """Pixels in a row band at the colour scale's two ends: yellow (largest positive cells) or the deepest purple
    (largest negative), when that purple is clearly not the map's own background."""
    n = 0
    for y in range(y0, y1 + 1, 2):
        for x in range(64, W, 2):
            r, g, b = px[x, y]
            if abs(r - YELLOW[0]) + abs(g - YELLOW[1]) + abs(b - YELLOW[2]) < 60:
                n += 1
            elif (g < 15 and abs(r - PURPLE[0]) < 30 and abs(b - PURPLE[2]) < 30
                  and (bg is None or abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 35)):
                n += 1
    return n


def columns(im):
    """Expiry columns, counted from the header line's text groups."""
    ls = _lines(im)
    if len(ls) < 2:
        return 0
    px, (W, _) = im.load(), im.size
    a, b = ls[1]
    xs = [x for x in range(64, W) if any(sum(px[x, y]) / 3 > 90 for y in range(a, b + 1))]
    return (1 + sum(1 for i in range(1, len(xs)) if xs[i] - xs[i - 1] > 12)) if xs else 0


def grid(im):
    """(header_bottom, row_centers, spot_index, pitch) or None when the layout is not recognised."""
    ls = _lines(im)
    if len(ls) < 12:
        return None
    rows = ls[2:]                                    # title line, then the expiry header, then one line per strike
    px = im.load()
    whites = [_white(px, l) for l in rows]
    spot = max(range(len(rows)), key=lambda i: whites[i])
    if whites[spot] < 0.4:
        return None
    centers = [(a + b) / 2 for a, b in rows]
    pitch = (centers[-1] - centers[0]) / (len(centers) - 1)
    if not 8 <= pitch <= 30:
        return None
    return int(rows[0][0] - pitch / 2), centers, spot, pitch


def crop(path, out_path, sym, spot, window_pct, with_range=False):
    """Write a cropped copy; returns (path to give the reader, notes), plus the strike range it shows when with_range."""
    from PIL import Image
    im = Image.open(path).convert("RGB")
    g = grid(im)
    if not g:
        out = str(path), [f"{Path(path).name}: layout not recognised (no price box found); read uncropped"]
        return (*out, None) if with_range else out
    top, centers, s, pitch = g
    W, H = im.size
    step = step_for(sym, spot)
    win = math.ceil(spot * window_pct / 100 / step)          # rows the reader copies on each side of spot
    half = max(15, math.ceil(win * 1.2))
    notes = []
    cols, budget = columns(im), float(os.environ.get("GD_CROP_MAX_CELLS") or 1000)
    if cols and (2 * half + 1) * cols > budget:
        # more cells than one answer holds: the reader would fall back to slow strike bands
        narrow = max(10, int((budget / cols - 1) // 2))
        if narrow < half:
            if narrow < win:
                notes.append(f"{Path(path).name}: {cols} expiry columns, so cropped to +/-{narrow * step:g} points (inside the "
                             f"read window's +/-{win * step:g}) to stay near {budget:.0f} cells; a screenshot with fewer "
                             "expiries would allow the full window")
            half = narrow
    lo, hi = max(0, s - half), min(len(centers) - 1, s + half)
    px = im.load()
    bg = _background(px, W, int(centers[0]), int(centers[-1]))
    band = lambda i: (int(centers[i] - pitch / 2), int(centers[i] + pitch / 2))
    beyond, dropped = [], []
    for i in list(range(0, lo)) + list(range(hi + 1, len(centers))):
        y0, y1 = band(i)
        if _extreme(px, W, y0 + 3, y1 - 3, bg=bg) < 8:           # the band's middle: no bleed from the next row
            continue
        if abs(i - s) > win:
            beyond.append(i)                    # outside the read window: the reader skips it, cropped or not
            continue
        nlo, nhi = min(lo, i), max(hi, i)       # a big node the reader would read: keep it, within 120% of the budget
        if not cols or (nhi - nlo + 1) * cols <= budget * 1.2:
            lo, hi = nlo, nhi
        else:
            dropped.append(i)
    if dropped:
        notes.append(f"{Path(path).name}: highlighted big node(s) about "
                     + ", ".join(f"{(s - i) * step:+g}" for i in sorted(dropped)) + " points from spot did not fit and were "
                     "cropped out: check them on the screenshot")
    if beyond:
        notes.append(f"{Path(path).name}: highlighted big node(s) beyond the read window (about "
                     + ", ".join(f"{(s - i) * step:+g}" for i in sorted(beyond)[:4]) + " points from spot): not read either way")
    s_strike = round(spot / step) * step                       # the price box sits on the printed strike nearest spot
    rng = (round(s_strike - (hi - s) * step, 2), round(s_strike + (s - lo) * step, 2))   # rows run from the highest strike down
    if lo == 0 and hi == len(centers) - 1:
        return (str(path), notes, None) if with_range else (str(path), notes)
    y0, y1 = band(lo)[0], min(H, band(hi)[1] + 1)
    out = Image.new("RGB", (W, top + (y1 - y0)), (10, 10, 10))
    out.paste(im.crop((0, 0, W, top)), (0, 0))
    out.paste(im.crop((0, y0, W, y1)), (0, top))
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    out.save(out_path)
    notes.append(f"{Path(path).name}: cropped to {hi - lo + 1} of {len(centers)} strikes x {cols or '?'} expiries "
                 f"(about +/-{half * step:g} points, step {step:g}; read window {window_pct:g}%)")
    rinfo = {"lo": rng[0], "hi": rng[1], "step": step, "cells": (hi - lo + 1) * (cols or 0)}
    if with_range and rinfo["cells"] > float(os.environ.get("GD_READER_ONE_SHOT_CELLS") or 600):
        # too many cells for one answer: cut band images that physically hold only their rows, so a band read cannot
        # run over into the whole grid (QQQ Dec 4: band 660-670 came back empty twice on the full image)
        per = max(4, int(os.environ.get("GD_READER_BAND_STRIKES") or 12))
        bands = []
        for j, a in enumerate(range(lo, hi + 1, per)):
            b = min(hi, a + per - 1)
            ya, yb = band(a)[0], min(H, band(b)[1] + 1)
            bim = Image.new("RGB", (W, top + (yb - ya)), (10, 10, 10))
            bim.paste(im.crop((0, 0, W, top)), (0, 0))
            bim.paste(im.crop((0, ya, W, yb)), (0, top))
            bp = Path(out_path).with_name(f"{Path(out_path).stem}-band{j + 1}.png")
            bim.save(bp)
            bands.append({"path": str(bp), "hi": s_strike + (s - a) * step, "lo": s_strike - (b - s) * step})
        rinfo["bands"] = bands
    return (str(out_path), notes, rinfo) if with_range else (str(out_path), notes)


def prepare(sym, paths, spot, window_pct, out_dir, with_ranges=False):
    """Crop every screenshot of one ticker (GD_AUTOCROP=0 turns it off). Never fails: on any error, the originals.
    with_ranges: also return, per image, the strike range it shows ({lo, hi, step} or None when not cropped)."""
    if (os.environ.get("GD_AUTOCROP") or "1").strip() in ("0", "false", "no") or not spot:
        return (list(paths), [], [None] * len(paths)) if with_ranges else (list(paths), [])
    new, notes, ranges = [], [], []
    for p in paths:
        try:
            q, n, r = crop(p, Path(out_dir) / "heatmaps" / "cropped" / (Path(p).stem + ".png"), sym, spot, window_pct,
                           with_range=True)
        except ImportError:
            out = list(paths), ["screenshots not cropped: Pillow is missing (.venv/bin/pip install pillow)"]
            return (*out, [None] * len(paths)) if with_ranges else out
        except Exception as e:
            q, n, r = str(p), [f"{Path(p).name}: not cropped ({type(e).__name__}: {str(e)[:100]})"], None
        new.append(q)
        notes += n
        ranges.append(r)
    return (new, notes, ranges) if with_ranges else (new, notes)
