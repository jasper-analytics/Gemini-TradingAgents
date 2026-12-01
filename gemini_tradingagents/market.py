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
    if age > float(os.environ.get("GD_MARKET_MAX_DAYS") or 5):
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
    g = (f.get("alignment") or {}).get("near", {}).get("gex_k") or 0.0
    pocket = (f.get("thresholds_k") or {}).get("pocket") or 0.0
    regime = "flat" if abs(g) < pocket else ("long gamma" if g > 0 else "short gamma")
    dist = lambda k: None if k is None else round((k - spot) / atr, 1)
    fl_life = ((f.get("shelf_life") or {}).get("floor") or {})
    return {"symbol": log["symbol"], "session": log["session"], "spot": spot, "regime": regime, "gex_near_k": round(g, 1),
            "king": f["king"]["strike"], "king_sign": f["king"]["sign"], "king_atr": f["king"]["distance_atr"],
            "floor": f.get("floor"), "floor_atr": dist(f.get("floor")), "floor_fades": bool(fl_life.get("expiring")),
            "floor_after": f.get("floor_after_front"),
            "ceiling": f.get("ceiling"), "ceiling_atr": dist(f.get("ceiling")),
            "pins": [(p["strike"], p.get("expiry")) for p in f.get("pin_zones") or []],
            "alignment": (f.get("alignment") or {}).get("near", {}).get("label")}


def backdrop(out_dir, asof):
    idx = []
    for s in _syms():
        log = latest(out_dir, s, asof)
        x = summarize(log) if log else None
        if x:
            idx.append(x)
    regimes = {x["regime"] for x in idx}
    label = ("n/a" if not idx else "long" if regimes == {"long gamma"} else "short" if regimes == {"short gamma"} else "mixed")
    return {"indexes": idx, "label": label, "missing": [s for s in _syms() if s not in {x["symbol"] for x in idx}]}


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
        return ("- no index map logged in the last few days (run `map SPX` / `map QQQ` after the close)" if b is not None else "- n/a")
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
    return "\n".join(out)
