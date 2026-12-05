"""Path chart: one self-contained HTML page per ticker and day (no libraries, opens in any browser).

It puts on one picture what the desk reads in words: the last 60 sessions as candles with EMA 20/50/200, the
significant GEX levels (King, floor, ceiling, secondary levels, pins) with a strike-by-strike GEX profile, air pockets,
an expected-range cone for the coming sessions (ATR x sqrt(days)) with expiry dates, and three conditional paths:

  Base  what the structure favours if nothing breaks: in long gamma, a drift toward the King or pin into its expiry;
        in short gamma, two-way swings with no pin.
  Up    a close above the first significant level overhead opens the way to the next one.
  Down  a close below the floor (or the first level below) opens the way to the next one; "fast" when the way crosses
        an air pocket or negative gamma.

A path's length is the time a typical move needs to cover its distance, (distance / ATR)^2 sessions, at most the
holding window. Paths are conditions, not forecasts: no probabilities. The playbook's rule applies: a node's sign
says how price moves through it, not which way it goes.
"""
import html
import math
import re
from collections import defaultdict
from datetime import date

from .data import _weekdays_between


def ema(xs, n):
    out, k, e = [], 2 / (n + 1), None
    for x in xs:
        e = x if e is None else e + k * (x - e)
        out.append(e)
    return out


def _net(cells, kind="GEX"):
    t = defaultdict(float)
    for c in cells or []:
        try:
            if c.get("kind") == kind:
                t[float(c["strike"])] += float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            pass
    return dict(t)


def main_expiry(cells, kind="GEX"):
    """Strike -> the expiry of its largest cell (by size), the date that level mostly lives in."""
    best = {}
    for c in cells or []:
        try:
            if c.get("kind") != kind:
                continue
            k, v = float(c["strike"]), abs(float(c["value_k"]))
        except (KeyError, TypeError, ValueError):
            continue
        if k not in best or v > best[k][0]:
            best[k] = (v, str(c.get("expiry") or "")[:10])
    return {k: e for k, (v, e) in best.items()}


def _md(e):
    try:
        d = date.fromisoformat(e)
        return f"{d:%b} {d.day}"
    except (ValueError, TypeError):
        return e or ""


def comma(t):
    """Thousands separators for the 4+ digit numbers in a text ('close above 7350' -> 'close above 7,350')."""
    return re.sub(r"(?<![\d.,\-])\d{4,}(\.\d+)?(?![\d\-])", lambda m: f"{float(m.group(0)):,.{len(m.group(1) or '.')-1}f}", t)


def _dl(e):
    """'2026-12-18' -> 'Fri 18 Dec' (reader-facing dates)."""
    try:
        d = date.fromisoformat(str(e)[:10])
        return f"{d:%a} {d.day} {d:%b}"
    except (ValueError, TypeError):
        return str(e)


def levels(f, cells):
    """Significant GEX levels in the active zone: King + nodes >= the significance threshold + secondary levels."""
    g = _net(cells)
    lo, hi = f["zone"]
    sig = f["thresholds_k"]["significant"]
    out = {}
    for k, v in g.items():
        if lo <= k <= hi and abs(v) >= sig:
            out[k] = v
    for x in f.get("secondary") or []:
        out[x["strike"]] = g.get(x["strike"], x["value_k"])
    for name in ("floor", "ceiling"):       # always shown, even when below the King-relative threshold
        k = f.get(name)
        if k is not None and lo <= k <= hi:
            out[k] = g.get(k, 0.0)
    return dict(sorted(out.items())), g


def _days(dist, atr, cap):
    return int(max(1, min(cap, round((abs(dist) / atr) ** 2)))) if atr else cap


def scenarios(f, cells, vol_state=None):
    from .gexmap import regime as _regime
    spot, atr, hold = f["spot"], f["atr"], int(f.get("hold_days") or 10)
    lv, _ = levels(f, cells)
    king, kv = f["king"]["strike"], f["king"]["value_k"]
    regime = _regime(f)
    pockets = f.get("air_pockets") or []
    session = date.fromisoformat(f["session"]) if f.get("session") else None
    calm = vol_state in ("falling", "curl down", "mixed", None)
    lo_z, hi_z = f["zone"]
    edge = "edge of the mapped range" if f.get("zone_clipped") else "edge of the active zone"
    # past a clipped zone the map was not read; past the active zone it was read but holds nothing significant
    beyond = "positioning beyond it unknown" if f.get("zone_clipped") else "the map shows nothing significant there"
    nolvl = "no mapped level" if f.get("zone_clipped") else "no significant level"
    fl_, ce_ = f.get("floor"), f.get("ceiling")

    def crosses(a, b):
        lo_, hi_ = sorted((a, b))
        neg = [k for k, v in lv.items() if lo_ < k < hi_ and v < 0]
        air = [p for p in pockets if p["from"] < hi_ and p["to"] > lo_]
        return neg, air

    def note(a, b):
        neg, air = crosses(a, b)
        bits = ([f"through -GEX {', '.join(format(k, 'g') for k in neg)}"] if neg else []) + (
            ["across an air pocket"] if air else [])
        return ("fast: " + " and ".join(bits)) if bits else "through positive gamma: expect a slower, stair-step move"

    def target(trig, up):
        """The next positive-gamma level (a brake) at least 0.5 ATR beyond the trigger; else any level that far;
        else the edge of what was mapped. Negative levels speed price up: they are paths, not targets."""
        far = [k for k in lv if (k >= trig + 0.5 * atr if up else k <= trig - 0.5 * atr)]
        far.sort(reverse=not up)
        pos = [k for k in far if lv[k] > 0]
        if pos:
            return pos[0], ""
        if far:
            return far[0], ""
        return (hi_z if up else lo_z), None

    out = []
    # base: in long gamma, drift toward the King, but only when the King lies between the floor and the ceiling
    inside = (fl_ is None or king >= fl_) and (ce_ is None or king <= ce_)
    if regime == "long gamma" and kv > 0 and abs(king - spot) <= 2 * atr and inside:
        n = hold
        if session and f["king"].get("expiry"):
            try:
                n = max(1, min(2 * hold, _weekdays_between(session, date.fromisoformat(f["king"]["expiry"]))))
            except ValueError:
                pass
        out.append({"name": "Base", "trigger": "nothing breaks (no close beyond the floor or ceiling)",
                    "target": king, "days": n,
                    "why": f"long gamma near spot: drift toward the King {king:g}" + (
                        f" into {_dl(f['king']['expiry'])}; the pull ends after that expiry" if f["king"].get("expiry") else "")
                    + ("" if calm else " (vol rising: pins weaken)")})
    elif regime == "short gamma":
        up1 = next((k for k in sorted(lv) if k > spot + 0.1 * atr), ce_)
        rng = (f" between {fl_:,g} and {up1:,g}" if fl_ is not None and up1 is not None and fl_ < spot else "")
        out.append({"name": "Base", "trigger": "nothing breaks", "target": spot, "days": hold,
                    "why": f"short gamma near spot: dealers amplify moves, expect two-way swings{rng} and no pin"})
    else:
        pins = [p for p in f.get("pin_zones") or [] if abs(p["strike"] - spot) <= atr
                and (fl_ is None or p["strike"] >= fl_) and (ce_ is None or p["strike"] <= ce_)]
        tgt = pins[0]["strike"] if pins else spot
        n = hold
        if pins and session and pins[0].get("expiry"):
            try:
                n = max(1, min(2 * hold, _weekdays_between(session, date.fromisoformat(pins[0]["expiry"]))))
            except ValueError:
                pass
        why = (f"pin zone {tgt:g} into {_dl(pins[0]['expiry'])}; the pull ends after that expiry" if pins else
               f"{regime} near spot; the King {king:g} lies outside the floor-ceiling band" if regime == "long gamma"
               else "no clear magnet near spot: range")
        out.append({"name": "Base", "trigger": "nothing breaks", "target": tgt, "days": n, "why": why})
    above = [k for k in lv if k > spot + 0.1 * atr]
    below = [k for k in lv if k < spot - 0.1 * atr]
    # up: trigger = the first level overhead (the ceiling when it is the first)
    if above:
        trig = above[0]
        tgt, tail = target(trig, True)
        out.append({"name": "Up", "trigger": f"daily close above {trig:g}", "target": tgt,
                    "days": _days(tgt - spot, atr, hold), "why": (note(trig, tgt) + (
                        "; +VEX above melts in calm vol" if ((f.get("vex") or {}).get("middle") or {}).get("above") == "+" and calm else "")
                    ) if tail is not None else f"{nolvl} beyond {trig:g}: toward the {edge} ({beyond})"})
    else:
        out.append({"name": "Up", "trigger": "no significant level overhead", "target": hi_z, "days": hold,
                    "why": f"open air to the {edge}"})
    # down: trigger = the floor (or the first level below)
    trig = fl_ if fl_ in below else (below[-1] if below else None)
    if trig is not None:
        tgt, tail = target(trig, False)
        fades = ((f.get("shelf_life") or {}).get("floor") or {}).get("expiring") and trig == fl_
        out.append({"name": "Down", "trigger": f"daily close below {trig:g}" + (" (this floor fades after this week)" if fades else ""),
                    "target": tgt, "days": _days(tgt - spot, atr, hold),
                    "why": note(tgt, trig) if tail is not None else f"{nolvl} below {trig:g}: toward the {edge} ({beyond})"})
    else:
        out.append({"name": "Down", "trigger": "no significant level below", "target": lo_z, "days": hold,
                    "why": f"no floor in the {'mapped range' if f.get('zone_clipped') else 'active zone'}"})
    return regime, out


def confluence(f, cells, emas):
    lv, _ = levels(f, cells)
    keys = dict(lv)
    for name in ("floor", "ceiling"):
        if f.get(name) is not None:
            keys.setdefault(f[name], 0)
    out = []
    for n, e in emas.items():
        near = [k for k in keys if abs(e - k) <= 0.3 * f["atr"]]
        if near:
            k = min(near, key=lambda k: abs(e - k))
            out.append(f"EMA{n} {e:,.2f} sits on {k:,g}" + (" (King)" if k == f["king"]["strike"] else ""))
    return out


def _expiries_ahead(f, n):
    if not f.get("session"):
        return []
    s = date.fromisoformat(f["session"])
    exps = sorted({e for layer in (f.get("layers") or {}).values() for e in layer})
    out = []
    for e in exps:
        try:
            d = _weekdays_between(s, date.fromisoformat(str(e)[:10]))
        except ValueError:
            continue
        if 0 < d <= n:
            out.append((d, str(e)[:10]))
    big = {f["king"].get("expiry")} | {p.get("expiry") for p in f.get("pin_zones") or []}
    return [(d, e, e in big) for d, e in out]


def uid(sym):
    """Ids inside one SVG must be unique in the page: the daily report holds many charts, most of them in hidden
    tabs, and a clip path or arrow marker referenced from a hidden chart is not applied."""
    return re.sub(r"[^A-Za-z0-9]", "", str(sym)) or "x"


def svg(sym, bars, f, cells, sc, regime):
    W, H = 1120, 560
    L, R, T, B = 60, 190, 30, 40          # margins; R holds the GEX profile
    bars = bars[-60:]
    hold = int(f.get("hold_days") or 10)
    proj = max([s["days"] for s in sc] + [hold])
    slots = len(bars) + proj + 5          # room for the labels at the end of the paths
    pw = W - L - R
    xs = lambda i: L + (i + 0.5) * pw / slots
    closes_all = [b[4] for b in bars]
    atr, spot = f["atr"], f["spot"]
    lv, g = levels(f, cells)
    ys_vals = [b[2] for b in bars] + [b[3] for b in bars] + [s["target"] for s in sc] + list(lv) + [spot + atr, spot - atr]
    ymin, ymax = min(ys_vals), max(ys_vals)
    pad = (ymax - ymin) * 0.05 or 1
    ymin, ymax = ymin - pad, ymax + pad
    core = list(lv) + [s["target"] for s in sc] + [spot + atr, spot - atr]
    if (max(core) - min(core)) / (ymax - ymin) < 0.35:
        H = 760             # long price history squeezes the levels: give the chart more height
    y = lambda p: T + (ymax - p) / (ymax - ymin) * (H - T - B)
    e = []
    a = e.append
    a(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Helvetica,Arial,sans-serif" font-size="11">')
    a(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')
    u = uid(sym)
    a(f'<defs><clipPath id="plot-{u}"><rect x="{L}" y="{T}" width="{W - L - R}" height="{H - T - B}"/></clipPath></defs>')
    a(f'<g clip-path="url(#plot-{u})">')
    # air pockets
    for p in f.get("air_pockets") or []:
        y1, y2 = y(min(p["to"], ymax)), y(max(p["from"], ymin))
        if y2 > y1:
            a(f'<rect x="{L}" y="{y1:.1f}" width="{pw}" height="{y2 - y1:.1f}" fill="#f2f2f2"/>')
    # projection area and cone
    x0 = xs(len(bars) - 1)
    a(f'<rect x="{x0:.1f}" y="{T}" width="{L + pw - x0:.1f}" height="{H - T - B}" fill="#f7fbff"/>')
    up = [(xs(len(bars) - 1 + d), y(spot + atr * math.sqrt(d))) for d in range(0, proj + 1)]
    dn = [(xs(len(bars) - 1 + d), y(spot - atr * math.sqrt(d))) for d in range(proj, -1, -1)]
    a('<polygon points="' + " ".join(f"{px:.1f},{py:.1f}" for px, py in up + dn) + '" fill="#dbe9f6" opacity="0.7"/>')
    nbig = 0
    for d, ex, big in _expiries_ahead(f, proj):
        px = xs(len(bars) - 1 + d)
        a(f'<line x1="{px:.1f}" y1="{T}" x2="{px:.1f}" y2="{H - B}" stroke="{"#b08900" if big else "#bbb"}" '
          f'stroke-dasharray="2,3" stroke-width="{1.5 if big else 0.8}"/>')
        if big:
            a(f'<text x="{px + 3:.1f}" y="{T + 12 + 14 * nbig}" fill="#b08900">exp {_md(ex)}</text>')
            nbig += 1
    # levels
    king = f["king"]["strike"]
    mexp = main_expiry(cells)
    rank = lambda k: (0 if k == king else 1 if k in (f.get("floor"), f.get("ceiling")) else 2, -abs(lv[k]))
    placed = []
    for k in sorted(lv, key=rank):
        v = lv[k]
        if not (ymin <= k <= ymax):
            continue
        col = "#c99700" if k == king else ("#159a7a" if v > 0 else "#c2185b")
        wdt = 2.2 if k == king else 1.1
        tag = ("King " if k == king else "") + ("floor " if k == f.get("floor") else "") + ("ceiling " if k == f.get("ceiling") else "")
        a(f'<line x1="{L}" y1="{y(k):.1f}" x2="{L + pw}" y2="{y(k):.1f}" stroke="{col}" stroke-width="{wdt}" opacity="0.8"/>')
        if any(abs(y(k) - p) < 12 for p in placed):
            continue            # too close to a label already drawn: the line stays, the table below lists it
        placed.append(y(k))
        a(f'<text x="{L + 3}" y="{y(k) - 3:.1f}" fill="{col}">{html.escape(tag)}{k:g} ({"+" if v > 0 else "-"}GEX {abs(v) / 1000:,.1f}M'
          f'{" · " + _md(mexp.get(k)) if mexp.get(k) else ""})</text>')
    # candles
    cw = max(2.0, pw / slots * 0.6)
    for i, b in enumerate(bars):
        o, h_, l_, c = b[1], b[2], b[3], b[4]
        col = "#2e9e6b" if c >= o else "#d9534f"
        px = xs(i)
        a(f'<line x1="{px:.1f}" y1="{y(h_):.1f}" x2="{px:.1f}" y2="{y(l_):.1f}" stroke="{col}"/>')
        top, bot = y(max(o, c)), y(min(o, c))
        a(f'<rect x="{px - cw / 2:.1f}" y="{top:.1f}" width="{cw:.1f}" height="{max(1.0, bot - top):.1f}" fill="{col}"/>')
    # EMAs, paths and the closing </g> are added by page()
    return e, (W, H, L, R, T, B, pw, xs, y, ymin, ymax, x0, proj, lv, g, closes_all)


STYLE = """body{font-family:Helvetica,Arial,sans-serif;font-size:13px;line-height:1.45;margin:18px;color:#222;max-width:1160px}
h1{font-size:22px}h2{font-size:18px;margin:14px 0 4px}h3{font-size:15px;margin:16px 0 6px}
table{border-collapse:collapse;margin:8px 0 16px}td,th{border:1px solid #ddd;padding:4px 8px;font-size:13px;text-align:left;vertical-align:top}
th{background:#f5f5f5;font-weight:600}ul{margin:6px 0;padding-left:20px}li{margin:2px 0}
code,pre,.mono{font-family:Menlo,Consolas,monospace;font-size:12px}.note{color:#666;font-size:12px}
svg text{font-family:Helvetica,Arial,sans-serif}"""

NOTE = """<p class="note">Grey bands: air pockets (little positioning, price moves through quickly). Blue cone: expected range,
spot &plusmn; ATR &times; &radic;days. Dashed gold lines: the King's and pins' expiries. Level labels: strike (sign, net
GEX across expiries &middot; the expiry most of it sits in). A node's sign says how price moves through it, not which way it
goes. Observe mode: research only, not financial advice.</p>"""


def page(sym, all_bars, f, cells, vol_state=None, title_extra=""):
    """The whole HTML page."""
    esc = html.escape
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{esc(sym)} paths {esc(str(f.get('session')))}</title>
<style>{STYLE}</style></head><body>
<h2 style="margin:0">{esc(sym)}: potential paths {esc(title_extra)}</h2>
{body(sym, all_bars, f, cells, vol_state)}
{NOTE}
</body></html>"""


def body(sym, all_bars, f, cells, vol_state=None, levels_table=True):
    """The chart and its tables, without the page around them (the daily report puts several in one page)."""
    closes = [b[4] for b in all_bars]
    emas_full = {n: ema(closes, n) for n in (20, 50, 200) if len(closes) >= n}
    regime, sc = scenarios(f, cells, vol_state)
    parts, (W, H, L, R, T, B, pw, xs, y, ymin, ymax, x0, proj, lv, g, _) = svg(sym, all_bars, f, cells, sc, regime)
    a = parts.append
    n_show = min(60, len(all_bars))
    colors = {20: "#f39c12", 50: "#2f6fd1", 200: "#7d3c98"}
    for n, ser in emas_full.items():
        pts = [(xs(i), y(v)) for i, v in enumerate(ser[-n_show:]) if ymin <= v <= ymax]
        if len(pts) > 1:
            a('<polyline fill="none" stroke="{}" stroke-width="1.4" points="{}"/>'.format(
                colors[n], " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)))
            a(f'<text x="{pts[-1][0] + 3:.1f}" y="{pts[-1][1] + 4:.1f}" fill="{colors[n]}">EMA{n}</text>')
    # paths
    pcol = {"Base": "#555555", "Up": "#1e8449", "Down": "#c0392b"}
    spot = f["spot"]
    used = []
    for s in sc:
        tx, ty = xs(n_show - 1 + s["days"]), y(min(max(s["target"], ymin), ymax))
        a(f'<line x1="{x0:.1f}" y1="{y(spot):.1f}" x2="{tx:.1f}" y2="{ty:.1f}" stroke="{pcol[s["name"]]}" stroke-width="2" '
          f'stroke-dasharray="6,4" marker-end="url(#arr{s["name"]}-{uid(sym)})"/>')
        ly = ty - 6
        while any(abs(ly - p) < 12 for p in used):
            ly += 12
        used.append(ly)
        a(f'<text x="{tx - 4:.1f}" y="{ly:.1f}" text-anchor="end" fill="{pcol[s["name"]]}" font-weight="bold">{s["name"]} {s["target"]:,.6g}</text>')
    a("<defs>" + "".join(
        f'<marker id="arr{k}-{uid(sym)}" markerWidth="8" markerHeight="8" refX="6" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="{v}"/></marker>'
        for k, v in pcol.items()) + "</defs>")
    # spot marker
    a(f'<circle cx="{x0:.1f}" cy="{y(spot):.1f}" r="3.5" fill="#000"/>')
    a("</g>")
    # GEX profile (right panel)
    px0 = L + pw + 20
    inview = {k: v for k, v in g.items() if ymin <= k <= ymax}
    mx = max([abs(v) for v in inview.values()] or [1])
    a(f'<line x1="{px0 + 70}" y1="{T}" x2="{px0 + 70}" y2="{H - B}" stroke="#999"/>')
    a(f'<text x="{px0}" y="{T - 10}" fill="#333">GEX by strike (all expiries)</text>')
    bh = max(1.0, min(8.0, (H - T - B) / max(1, len(inview)) * 0.7))
    for k, v in inview.items():
        wv = abs(v) / mx * 68
        xx = px0 + 70 if v > 0 else px0 + 70 - wv
        a(f'<rect x="{xx:.1f}" y="{y(k) - bh / 2:.1f}" width="{wv:.1f}" height="{bh:.1f}" fill="{"#159a7a" if v > 0 else "#c2185b"}"/>')
    # axes
    for i in range(6):
        p = ymin + (ymax - ymin) * i / 5
        a(f'<text x="{L - 6}" y="{y(p) + 4:.1f}" text-anchor="end" fill="#666">{p:,.2f}</text>')
        a(f'<line x1="{L}" y1="{y(p):.1f}" x2="{L + pw}" y2="{y(p):.1f}" stroke="#eee"/>')
    bars60 = all_bars[-n_show:]
    for i in range(0, n_show, 10):
        a(f'<text x="{xs(i):.1f}" y="{H - B + 15}" text-anchor="middle" fill="#666">{bars60[i][0][5:]}</text>')
    a(f'<text x="{x0 + 4:.1f}" y="{H - B + 15}" fill="#2f6fd1">next {proj} sessions</text>')
    a("</svg>")
    conf = confluence(f, cells, {n: s[-1] for n, s in emas_full.items()})
    esc = html.escape
    rows = "".join(f"<tr><td style='color:{pcol[s['name']]};font-weight:bold'>{s['name']}</td><td>{esc(comma(s['trigger']))}</td>"
                   f"<td>{s['target']:,.6g} ({(s['target'] - spot) / f['atr']:+.1f} ATR)</td><td>~{s['days']}</td><td>{esc(comma(s['why']))}</td></tr>"
                   for s in sc)
    ema_line = " · ".join(f"EMA{n} {s[-1]:,.2f}" for n, s in emas_full.items())
    sub = (f"session {esc(str(f.get('session')))} · spot {spot:,g} · ATR {f['atr']:,.2f} · <b>{regime}</b> near spot · "
           + (f"strikes read: +/-{f.get('window_pct'):g}% of spot · " if f.get("zone_clipped") else "") +
           f"vol {esc(str(vol_state))} · {ema_line}")
    mexp = main_expiry(cells)
    lv_rows = "".join(f"<tr><td>{k:g}</td><td>{'+' if v > 0 else '-'}GEX</td><td>{v / 1000:,.2f}M</td>"
                      f"<td>{esc(mexp.get(k, ''))}</td><td>{(k - spot) / f['atr']:+.1f}</td></tr>" for k, v in lv.items())
    return f"""<div class="note">{sub}</div>
{''.join(parts)}
<h3>Paths (conditions, not forecasts)</h3>
<table><tr><th>Path</th><th>Trigger</th><th>Target</th><th>Sessions</th><th>Why</th></tr>{rows}</table>
<div class="note">EMA confluence: {esc('; '.join(conf)) if conf else 'none within 0.3 ATR of a level'}</div>
""" + (f"""<h3>Significant GEX levels in the active zone ({f['zone'][0]:g}-{f['zone'][1]:g})</h3>
<table><tr><th>Strike</th><th>Sign</th><th>Net GEX</th><th>Main expiry</th><th>ATR from spot</th></tr>{lv_rows}</table>""" if levels_table else "")


def write(path, sym, all_bars, f, cells, vol_state=None, title_extra=""):
    if not f or not all_bars:
        return None
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(page(sym, all_bars, f, cells, vol_state, title_extra), encoding="utf-8")
    return str(p)
