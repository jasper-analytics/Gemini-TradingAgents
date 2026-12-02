"""Map features computed in Python from the cells the reader copied (playbook phase 1b). No model calls.

Three expiry layers, read on different clocks: front (up to 7 days: speed, entries, stops), middle (8-30 days:
drift, GEX/VEX alignment) and back (31-90 days: gravity, whether support survives a volatility spike). Every level
is judged inside an active zone (spot +/- ATR14 x sqrt(holding days)); nodes outside it are dormant. Sizes are
relative to the King (the largest absolute GEX strike), never absolute dollars, which differ by ticker.

Signs come from the printed numbers (the reader copies the minus sign); colour is never used."""
import math
import os
from collections import defaultdict
from datetime import date

LAYERS = (("front", 0, 7), ("middle", 8, 30), ("back", 31, 90))


def _env(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


def _dte(expiry, session):
    try:
        return (date.fromisoformat(str(expiry)[:10]) - session).days
    except ValueError:
        return None


def _layer(d):
    for name, lo, hi in LAYERS:
        if d is not None and lo <= d <= hi:
            return name
    return None


def _totals(cells, kind, layers):
    t = defaultdict(float)
    for c in cells:
        if c["kind"] == kind and c["layer"] in layers:
            t[c["strike"]] += c["value_k"]
    return t


def _sgn(v, tiny=0.0):
    return 0 if abs(v) <= tiny else (1 if v > 0 else -1)


def _s(v):
    return {1: "+", -1: "-", 0: "flat"}[v]


def features(cells, spot, session, atr, hold_days=None, window_pct=None):
    """All map features as one dict, or None if there is nothing to compute from."""
    if not cells or not spot or not atr or atr != atr:
        return None
    if isinstance(session, str):
        session = date.fromisoformat(session[:10])
    hold = hold_days or _env("GD_HOLD_DAYS", "10")
    half = atr * math.sqrt(hold)
    zone = (spot - half, spot + half)
    clipped = False
    if window_pct:          # never analyse strikes the reader did not copy: absence there is not an air pocket
        w = float(window_pct) / 100
        if zone[0] < spot * (1 - w) or zone[1] > spot * (1 + w):
            zone, clipped = (max(zone[0], spot * (1 - w)), min(zone[1], spot * (1 + w))), True
    cs = []
    for c in cells:
        try:
            k, s, v = c.get("kind"), float(c["strike"]), float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            continue
        d = _dte(c.get("expiry"), session)
        if k in ("GEX", "VEX") and _layer(d):
            cs.append({"kind": k, "strike": s, "value_k": v, "dte": d, "layer": _layer(d), "expiry": str(c.get("expiry"))[:10]})
    if not any(c["kind"] == "GEX" for c in cs):
        return None
    ladder = sorted({c["strike"] for c in cs})
    inzone = lambda k: zone[0] <= k <= zone[1]
    g_all = _totals(cs, "GEX", ("front", "middle", "back"))
    g_near = _totals(cs, "GEX", ("front", "middle"))
    v_mid, v_back = _totals(cs, "VEX", ("middle",)), _totals(cs, "VEX", ("back",))
    v_near = _totals(cs, "VEX", ("front", "middle"))
    king_k = max(g_all, key=lambda k: abs(g_all[k]))
    king_v = g_all[king_k]
    sig, pocket = _env("GD_NODE_SIG", "0.33") * abs(king_v), _env("GD_POCKET", "0.10") * abs(king_v)
    vmax = max([abs(x) for x in list(v_near.values()) + list(v_back.values())] or [0])
    vtiny = _env("GD_POCKET", "0.10") * vmax
    king_cells = [c for c in cs if c["kind"] == "GEX" and c["strike"] == king_k]
    king_exp = max(king_cells, key=lambda c: abs(c["value_k"]))["expiry"] if king_cells else None
    f = {"spot": spot, "atr": atr, "hold_days": hold, "session": session.isoformat(), "zone_clipped": clipped,
         "window_pct": window_pct, "zone": [round(zone[0], 2), round(zone[1], 2)],
         "thresholds_k": {"significant": round(sig, 1), "pocket": round(pocket, 1)},
         "layers": {name: sorted({c["expiry"] for c in cs if c["layer"] == name}) for name, _, _ in LAYERS},
         "king": {"strike": king_k, "value_k": round(king_v, 1), "sign": _s(_sgn(king_v)), "expiry": king_exp,
                  "in_zone": inzone(king_k), "distance_atr": round((king_k - spot) / atr, 2)}}
    sig_near = sorted(k for k in g_near if abs(g_near[k]) >= sig and inzone(k))
    below = [k for k in sig_near if k < spot]
    above = [k for k in sig_near if k > spot]
    nb, na = (below[-1] if below else None), (above[0] if above else None)
    f["configuration"] = {"below": None if nb is None else {"strike": nb, "sign": _s(_sgn(g_near[nb]))},
                          "above": None if na is None else {"strike": na, "sign": _s(_sgn(g_near[na]))},
                          "label": f"{_s(_sgn(g_near[nb])) + 'GEX' if nb is not None else 'none'} below / "
                                   f"{_s(_sgn(g_near[na])) + 'GEX' if na is not None else 'none'} above"}
    pos_b = [k for k in g_near if inzone(k) and k < spot and g_near[k] > 0]
    pos_a = [k for k in g_near if inzone(k) and k > spot and g_near[k] > 0]
    f["floor"] = max(pos_b, key=lambda k: g_near[k]) if pos_b else None
    f["ceiling"] = max(pos_a, key=lambda k: g_near[k]) if pos_a else None
    band = lambda t: sum(v for k, v in t.items() if abs(k - spot) <= atr)
    def align(gt, vt):
        g, v = band(gt), band(vt)
        gs = 0 if abs(g) < pocket else _sgn(g)
        vs = _sgn(v, vtiny) if vt else None
        label = "n/a" if vs is None else ("VEX dominant (GEX flat)" if gs == 0 and vs != 0 else f"{_s(gs)}GEX / {_s(vs)}VEX")
        return {"gex_k": round(g, 1), "vex_k": round(v, 1) if vt else None, "label": label}
    f["alignment"] = {"near": align(g_near, v_mid or v_near), "back": align(_totals(cs, "GEX", ("back",)), v_back)}
    def vloc(t):
        if not t:
            return None
        b = sum(v for k, v in t.items() if inzone(k) and k < spot)
        a = sum(v for k, v in t.items() if inzone(k) and k > spot)
        return {"below_k": round(b, 1), "above_k": round(a, 1), "below": _s(_sgn(b, vtiny)), "above": _s(_sgn(a, vtiny))}
    f["vex"] = {"middle": vloc(v_mid), "back": vloc(v_back)}
    lo_k, hi_k = sorted((spot, king_k))
    f["gatekeepers"] = [{"strike": k, "sign": _s(_sgn(g_all[k])), "share_of_king": round(abs(g_all[k]) / abs(king_v), 2)}
                        for k in sorted(g_all) if lo_k < k < hi_k and k != king_k and abs(g_all[k]) >= sig]
    pockets, run = [], []
    for k in [k for k in ladder if inzone(k)] + [None]:
        if k is not None and abs(g_near.get(k, 0.0)) < pocket:
            run.append(k)
            continue
        if len(run) >= 2:
            pockets.append({"from": run[0], "to": run[-1], "side": "below" if run[-1] < spot else "above" if run[0] > spot else "around"})
        run = []
    f["air_pockets"] = pockets
    pins = []
    for k in sorted(g_near):
        if inzone(k) and g_near[k] >= sig and v_near.get(k, 0.0) > vtiny:
            pos = [c for c in cs if c["kind"] == "GEX" and c["strike"] == k and c["layer"] in ("front", "middle") and c["value_k"] > 0]
            big = max(pos, key=lambda c: c["value_k"])["expiry"] if pos else None     # the expiry that carries the pin
            pins.append({"strike": k, "expiry": big, "distance_atr": round((k - spot) / atr, 2)})
    f["pin_zones"] = pins
    pts = [(k, _sgn(g_near.get(k, 0.0), pocket)) for k in ladder if inzone(k)]
    pts = [(k, s) for k, s in pts if s != 0]
    flips = []
    for (k1, s1), (k2, s2) in zip(pts, pts[1:]):
        if s1 != s2:
            vs1, vs2 = _sgn(v_near.get(k1, 0.0), vtiny), _sgn(v_near.get(k2, 0.0), vtiny)
            flips.append({"between": [k1, k2], "below_sign": _s(s1), "above_sign": _s(s2),
                          "joint_vex_flip": bool(vs1 and vs2 and vs1 != vs2),
                          "distance_atr": round(((k1 + k2) / 2 - spot) / atr, 2)})
    f["polarity_levels"] = flips
    stacks = []
    for k1, k2 in zip(sig_near, sig_near[1:]):
        s1, s2 = _sgn(g_near[k1]), _sgn(g_near[k2])
        if s1 != s2 and k2 - k1 <= atr:
            inner = k1 if abs(k1 - spot) < abs(k2 - spot) else k2
            stacks.append({"lower": k1, "upper": k2, "type": "rug (+GEX over -GEX)" if s2 > 0 else "slingshot (-GEX over +GEX)",
                           "inner": inner})
    f["stacked_nodes"] = stacks
    g_front = _totals(cs, "GEX", ("front",))
    g_later = _totals(cs, "GEX", ("middle", "back"))
    def life(k, total):
        if k is None:
            return None
        fr, after = g_front.get(k, 0.0), g_later.get(k, 0.0)
        exp = total != 0 and (_sgn(after, pocket) != _sgn(total) or abs(after) < 0.5 * abs(total))
        return {"strike": k, "front_k": round(fr, 1), "after_front_k": round(after, 1), "expiring": bool(exp)}
    f["shelf_life"] = {"floor": life(f["floor"], g_near.get(f["floor"], 0.0) if f["floor"] is not None else 0.0),
                       "king": life(king_k, king_v),
                       "ceiling": life(f["ceiling"], g_near.get(f["ceiling"], 0.0) if f["ceiling"] is not None else 0.0)}
    later_b = [k for k in g_later if inzone(k) and k < spot and g_later[k] >= sig]
    f["floor_after_front"] = max(later_b, key=lambda k: g_later[k]) if later_b else None
    # a dominant King (3x the next node or more) makes King-relative thresholds blind to every other level:
    # list the next tier separately, scaled to the largest node other than the King (labels are unchanged)
    others = sorted((abs(v) for k, v in g_all.items() if k != king_k), reverse=True)
    f["secondary"] = []
    if others and abs(king_v) >= 3 * others[0]:
        sec = _env("GD_NODE_SIG", "0.33") * others[0]
        f["secondary"] = [{"strike": k, "sign": _s(_sgn(g_all[k])), "value_k": round(g_all[k], 1),
                           "distance_atr": round((k - spot) / atr, 2)}
                          for k in sorted(g_all) if k != king_k and inzone(k) and abs(g_all[k]) >= sec]
    f["dormant"] = [{"strike": k, "sign": _s(_sgn(g_all[k])), "share_of_king": round(abs(g_all[k]) / abs(king_v), 2)}
                    for k in sorted(g_all) if abs(g_all[k]) >= sig and not inzone(k)]
    return f


def regime(f):
    """long gamma / short gamma / flat near spot (+/-1 ATR, front+middle expiries), flat under the air-pocket size."""
    if not f:
        return "n/a"
    g = ((f.get("alignment") or {}).get("near") or {}).get("gex_k") or 0.0
    pocket = (f.get("thresholds_k") or {}).get("pocket") or 0.0
    return "flat" if abs(g) < pocket else ("long gamma" if g > 0 else "short gamma")


def text(f):
    """The block that goes into the prompts and the report."""
    if not f:
        return ""
    k = f["king"]
    ne = lambda xs: ", ".join(str(x) for x in xs) or "none"
    clip = f" (clipped to the strikes read, +/-{f.get('window_pct'):g}% of spot)" if f.get("zone_clipped") else ""
    lines = [f"MAP FEATURES (Python, from the copied cells; active zone {f['zone'][0]:g}-{f['zone'][1]:g}{clip} = spot +/- ATR x "
             f"sqrt({f['hold_days']:g} days); significant = 33%+ of the King, air pocket = under 10%)",
             f"Expiry layers: front (<=7d) {ne(f['layers']['front'])}; middle (8-30d) {ne(f['layers']['middle'])}; "
             f"back (31-90d) {ne(f['layers']['back'])}",
             f"King: {k['strike']:g} ({k['sign']}GEX, {k['value_k']:,.0f}K, largest in expiry {k['expiry']}), "
             f"{k['distance_atr']:+.1f} ATR from spot" + ("" if k["in_zone"] else " - DORMANT (outside the active zone)"),
             f"Configuration around spot (GEX <=30d): {f['configuration']['label']}"
             + ((" (nearest significant: " + ", ".join(
                 f"{side} {f['configuration'][side]['strike']:g}" for side in ("below", "above") if f['configuration'][side]) + ")")
                if (f['configuration']['below'] or f['configuration']['above']) else ""),
             f"Floor (largest +GEX below, in zone): {'none' if f['floor'] is None else format(f['floor'], 'g')} · "
             f"ceiling (largest +GEX above): {'none' if f['ceiling'] is None else format(f['ceiling'], 'g')}",
             f"Alignment near spot (+/-1 ATR): near-term {f['alignment']['near']['label']}; back (31-90d) {f['alignment']['back']['label']}"]
    for name in ("middle", "back"):
        v = f["vex"].get(name)
        if v:
            lines.append(f"VEX {name} layer in zone: below spot {v['below']} ({v['below_k']:,.0f}K), above {v['above']} ({v['above_k']:,.0f}K)")
    sl = f.get("shelf_life") or {}
    by = {}  # one entry per strike: "floor and King 350 (...)" when the floor and King are the same strike
    for name, x in sl.items():
        if x and x["expiring"]:
            by.setdefault(x["strike"], ([], x))[0].append("King" if name == "king" else name)
    ex = [f"{' and '.join(names)} {k:g} ({x['front_k']:,.0f}K of it in the front week; {x['after_front_k']:,.0f}K after)"
          for k, (names, x) in by.items()]
    if ex:
        fa = f.get("floor_after_front")
        lines.append("Shelf life: mostly front-week, so it fades after this week's expiries: " + "; ".join(ex)
                     + f". Floor after the front week: {'none significant' if fa is None else format(fa, 'g')}")
    if f.get("secondary"):
        lines.append("Secondary levels (the King dominates; 33%+ of the next largest node): " + ", ".join(
            f"{x['strike']:g} ({x['sign']}, {x['value_k']:,.0f}K)" for x in f["secondary"]))
    if f["gatekeepers"]:
        lines.append("Gatekeepers between spot and the King: " + ", ".join(f"{g['strike']:g} ({g['sign']}, {g['share_of_king']:.0%} of King)" for g in f["gatekeepers"]))
    if f["air_pockets"]:
        lines.append("Air pockets (paths, not targets): " + ", ".join(f"{p['from']:g}-{p['to']:g} ({p['side']})" for p in f["air_pockets"]))
    if f["pin_zones"]:
        lines.append("Pin zones (+GEX and +VEX): " + ", ".join(f"{p['strike']:g} (into {p['expiry']})" for p in f["pin_zones"]))
    if f["polarity_levels"]:
        lines.append("GEX polarity levels: " + ", ".join(
            f"{p['between'][0]:g}/{p['between'][1]:g} ({p['below_sign']} below, {p['above_sign']} above"
            + (", JOINT with VEX" if p["joint_vex_flip"] else "") + ")" for p in f["polarity_levels"]))
    if f["stacked_nodes"]:
        lines.append("Stacked nodes (springs): " + ", ".join(f"{s['lower']:g}/{s['upper']:g} {s['type']}, trigger {s['inner']:g}" for s in f["stacked_nodes"]))
    if f["dormant"]:
        lines.append("Dormant large nodes (outside the zone; possible hedges unless they grow): "
                     + ", ".join(f"{d['strike']:g} ({d['sign']}, {d['share_of_king']:.0%})" for d in f["dormant"]))
    return "\n".join(lines)
