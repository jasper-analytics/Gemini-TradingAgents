"""Market backdrop (playbook phase 3): the latest logged index maps (`map SPX`, `map QQQ`) read into a few facts that
every full run reports next to the stock's own map: is each index long or short gamma near its price, where are its
King, floor and ceiling, and which pins lead into which expiry.

Observe mode, like the rest of the GEX/VEX read: it is not given to the judge and changes no verdict. It adds a
`market` label (long / short / mixed) to journal.csv and shadow.csv, and a `market_short_gamma` warning to a long
trade when an index is short gamma with no floor within 1.5 of its ATRs, so `score` can show whether that matters.
"""
import json
import os
from datetime import date
from pathlib import Path


def _syms():
    return [s.strip().upper() for s in os.environ.get("GD_MARKET_SYMBOLS", "SPX,QQQ").split(",") if s.strip()]


def latest(out_dir, sym, asof):
    """The newest logged map for sym with session on or before asof (YYYY-MM-DD), if not older than GD_MARKET_MAX_DAYS."""
    d = Path(out_dir) / "maps" / sym
    if not d.is_dir():
        return None
    logs = sorted(p for p in d.glob("*.json") if p.stem <= asof)
    if not logs:
        return None
    age = (date.fromisoformat(asof) - date.fromisoformat(logs[-1].stem)).days
    if age > float(os.environ.get("GD_MARKET_MAX_DAYS") or 7):
        return None
    try:
        return json.loads(logs[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def summarize(log):
    f = log.get("features") or {}
    if not f:
        return None
    spot, atr = f["spot"], f["atr"] or 1
    from .gexmap import regime as _regime
    g = (f.get("alignment") or {}).get("near", {}).get("gex_k") or 0.0
    regime = _regime(f)
    dist = lambda k: None if k is None else round((k - spot) / atr, 1)
    fl_life = ((f.get("shelf_life") or {}).get("floor") or {})
    return {"symbol": log["symbol"], "session": log["session"], "spot": spot, "regime": regime, "gex_near_k": round(g, 1),
            "king": f["king"]["strike"], "king_sign": f["king"]["sign"], "king_atr": f["king"]["distance_atr"],
            "floor": f.get("floor"), "floor_atr": dist(f.get("floor")), "floor_fades": bool(fl_life.get("expiring")),
            "floor_after": f.get("floor_after_front"),
            "ceiling": f.get("ceiling"), "ceiling_atr": dist(f.get("ceiling")),
            "pins": [(p["strike"], p.get("expiry")) for p in f.get("pin_zones") or []],
            "alignment": (f.get("alignment") or {}).get("near", {}).get("label")}


def vix_read(log, share=None):
    """The VIX map read the VIX way (not as a stock): dealer positioning in VIX options, from the copied GEX cells.
    VIX options settle on the VIX future of their month, so distances from spot VIX are approximate.
    - pivot: the largest strike by size (the King); a -GEX pivot means a move through it tends to accelerate;
    - settle: the largest +GEX strike below spot, where a falling VIX tends to slow down (calm-down path);
    - brake: the largest +GEX strike above spot, where a spike tends to stall;
    - accelerants: -GEX strikes above spot (a spike runs through them) and below (a drop runs through them).
    Strikes count when they are at least `share` (GD_VIX_NODE_SHARE, 0.10) of the pivot's size."""
    if not log or not log.get("cells"):
        return None
    share = float(share if share is not None else (os.environ.get("GD_VIX_NODE_SHARE") or 0.10))
    spot = float(log.get("spot") or (log.get("features") or {}).get("spot") or 0)
    net, by_exp = {}, {}
    for c in log["cells"]:
        if str(c.get("kind", "GEX")).upper() != "GEX":
            continue
        try:
            k, v = float(c["strike"]), float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            continue
        net[k] = net.get(k, 0.0) + v
        e = str(c.get("expiry"))[:10]
        by_exp[e] = by_exp.get(e, 0.0) + abs(v)
    if not net or not spot:
        return None
    pivot = max(net, key=lambda k: abs(net[k]))
    big = {k: v for k, v in net.items() if abs(v) >= share * abs(net[pivot])}
    above = sorted((k for k in big if k > spot))
    below = sorted((k for k in big if k < spot), reverse=True)
    pos_below = [k for k in below if big[k] > 0]
    pos_above = [k for k in above if big[k] > 0]
    return {"symbol": log.get("symbol", "VIX"), "session": log.get("session"), "spot": spot,
            "pivot": pivot, "pivot_k": round(net[pivot], 1), "settle": max(pos_below, key=lambda k: big[k]) if pos_below else None,
            "brake": max(pos_above, key=lambda k: big[k]) if pos_above else None,
            "acc_above": [k for k in above if big[k] < 0 and k != pivot],
            "acc_below": [k for k in below if big[k] < 0 and k != pivot],
            "nodes": {k: round(v, 1) for k, v in sorted(big.items())},
            "main_expiry": max(by_exp, key=by_exp.get) if by_exp else None}


def vix_text(v):
    if not v:
        return None
    m = lambda k: f"{k:g}" if k is not None else "none"
    side = "accelerates" if v["pivot_k"] < 0 else "slows"
    calm = (f"a VIX close below {m(v['pivot'])}" + (f" tends to run toward {m(v['settle'])}" if v["settle"] is not None else "")
            if v["pivot"] < v["spot"] else (f"a VIX close below {m(v['acc_below'][0])}" if v["acc_below"] else "no level below"))
    up = [k for k in v["acc_above"] if v["brake"] is None or k < v["brake"]]
    stress = ("a VIX rise" + (f" through {', '.join(m(k) for k in up)}" if up else "") +
              (f" tends to stall at {m(v['brake'])}" if v["brake"] is not None else " has no brake on the map"))
    return (f"- VIX ({v['session']}, {v['spot']:g}): pivot {m(v['pivot'])} ({'-' if v['pivot_k'] < 0 else '+'}GEX: a move through "
            f"it {side}) · settle {m(v['settle'])} · brake {m(v['brake'])} · accelerants above "
            f"{', '.join(m(k) for k in v['acc_above']) or 'none'}, below {', '.join(m(k) for k in v['acc_below']) or 'none'}"
            f" · mostly the {v['main_expiry']} expiry\n"
            f"  calm-down path: {calm}; stress path: {stress}. (VIX options settle on that month's VIX future: "
            "levels are approximate.)")


def backdrop(out_dir, asof):
    idx = []
    for s in _syms():
        log = latest(out_dir, s, asof)
        x = summarize(log) if log else None
        if x:
            idx.append(x)
    regimes = {x["regime"] for x in idx}
    label = ("n/a" if not idx else "long" if regimes == {"long gamma"} else "short" if regimes == {"short gamma"} else "mixed")
    vlog = latest(out_dir, (os.environ.get("GD_MARKET_VIX") or "VIX").upper(), asof) if (os.environ.get("GD_MARKET_VIX") or "VIX") else None
    return {"indexes": idx, "label": label, "missing": [s for s in _syms() if s not in {x["symbol"] for x in idx}],
            "vix": vix_read(vlog) if vlog and vlog.get("use") else None}


def weak_floor(x):
    """Short gamma with no floor within 1.5 ATR (or a floor that fades with this week's expiries)."""
    return x["regime"] == "short gamma" and (x["floor"] is None or (x["floor_atr"] or 0) < -1.5 or x["floor_fades"])


def apply(read, b):
    """Add the market warning to one trade read (a dict from playbook.read)."""
    if not b or read.get("side") != "long":
        return read
    weak = [x["symbol"] for x in b["indexes"] if weak_floor(x)]
    if weak:
        read.setdefault("warnings", []).append(f"market: {', '.join(weak)} short gamma with no floor within 1.5 ATR: "
                                               "a market drop would be amplified, not cushioned")
        read.setdefault("warning_codes", []).append("market_short_gamma")
    return read


def text(b):
    if not b or not b["indexes"]:
        vt = vix_text((b or {}).get("vix"))
        return ("- no index map logged in the last few days (run `map SPX` / `map QQQ` after the close)" if b is not None else
                "- n/a") + (f"\n{vt}" if vt else "")
    out = []
    for x in b["indexes"]:
        fl = "none" if x["floor"] is None else f"{x['floor']:g} ({x['floor_atr']:+.1f} ATR" + (
            f", fades this week; after: {x['floor_after']:g})" if x["floor_fades"] and x["floor_after"] is not None else
            ", fades this week)" if x["floor_fades"] else ")")
        ce = "none" if x["ceiling"] is None else f"{x['ceiling']:g} ({x['ceiling_atr']:+.1f} ATR)"
        pins = ", ".join(f"{k:g} into {e}" for k, e in x["pins"]) or "none"
        out.append(f"- {x['symbol']} ({x['session']}, spot {x['spot']:g}): **{x['regime']}** near spot · King {x['king']:g} "
                   f"({x['king_sign']}GEX, {x['king_atr']:+.1f} ATR) · floor {fl} · ceiling {ce} · pins {pins}")
    out.append(f"- market label: **{b['label']}**" + (f" (no recent map: {', '.join(b['missing'])})" if b["missing"] else ""))
    vt = vix_text(b.get("vix"))
    if vt:
        out.append(vt)
    return "\n".join(out)
