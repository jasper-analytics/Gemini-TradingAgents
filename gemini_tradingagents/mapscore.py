"""Map scorecard: do the GEX maps' claims come true more often than chance?

Every logged map (`reports/maps/<TICKER>/<session>.json`, written by `map`, `daily` and full runs) makes a few claims
that later prices can check. For each claim the scorecard counts hits and compares them with what CHANCE gives for the
same ticker and the same distance from the price, measured on that ticker's own history (the 3 years before the map):

- regime: in long gamma the next GD_MAPSCORE_DAYS (5) sessions should move less than usual (range in ATR, against the
  ticker's own average 5-session range); in short gamma more;
- floor: no daily close below the floor within those sessions (chance: how often a level that far below held);
- ceiling: no daily close above the ceiling within those sessions;
- pin: at the close on the pin's expiry, price nearer the pin strike than it was when the map was taken (chance: how
  often price ended nearer an equally distant level after the same number of sessions).

A claim whose window has not finished yet is counted as pending. Only maps marked "used" count. Free: no model calls.
"""
import json
import os
from datetime import date
from pathlib import Path

from . import data
from .templates import _atr_series


def _env(k, d):
    try:
        return float(os.environ.get(k) or d)
    except ValueError:
        return float(d)


def logs(out_dir):
    d = Path(out_dir) / "maps"
    out = []
    for p in sorted(d.glob("*/*.json")) if d.is_dir() else []:
        try:
            lg = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        from .options_map import VOL_INDEXES
        if str(lg.get("symbol", "")).upper() in VOL_INDEXES:
            continue                 # VIX maps make different claims; they are not scored with the equity maps
        if lg.get("use") and lg.get("features") and lg.get("session"):
            out.append(lg)
    return out


def _idx(bars, day):
    """Index of the last bar on or before day."""
    k = None
    for i, b in enumerate(bars):
        if b[0] <= day:
            k = i
        else:
            break
    return k


def _hist(bars, i, years=3):
    return max(1, i - int(years * 252))


def base_hold(closes, atr, i0, i1, dist, h, below=True):
    """Share of past days (i0..i1) where a level `dist` ATR away (below or above) was not closed through in h sessions."""
    ok = n = 0
    for i in range(i0, min(i1, len(closes) - h)):
        if atr[i] != atr[i] or not atr[i]:
            continue
        lvl = closes[i] - dist * atr[i] if below else closes[i] + dist * atr[i]
        nxt = closes[i + 1:i + 1 + h]
        n += 1
        ok += (min(nxt) >= lvl) if below else (max(nxt) <= lvl)
    return ok / n if n else None


def base_nearer(closes, atr, i0, i1, off, k):
    """Share of past days where price ended nearer a level `off` ATR away after k sessions than it started."""
    ok = n = 0
    for i in range(i0, min(i1, len(closes) - k)):
        if atr[i] != atr[i] or not atr[i]:
            continue
        lvl = closes[i] + off * atr[i]
        n += 1
        ok += abs(closes[i + k] - lvl) < abs(closes[i] - lvl)
    return ok / n if n else None


def base_range(bars, atr, i0, i1, h):
    vals = []
    for i in range(i0, min(i1, len(bars) - h)):
        if atr[i] != atr[i] or not atr[i]:
            continue
        seg = bars[i + 1:i + 1 + h]
        vals.append((max(b[2] for b in seg) - min(b[3] for b in seg)) / atr[i])
    return sum(vals) / len(vals) if vals else None


def score(out_dir, bars_fn=None, h=None):
    """{claim: {"n", "hits", "expected", "pending", "rows"}} plus per-regime range ratios."""
    from .gexmap import regime
    h = int(h or _env("GD_MAPSCORE_DAYS", 5))
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=4 * 252))
    res = {k: {"n": 0, "hits": 0, "expected": 0.0, "pending": 0, "rows": []} for k in ("floor", "ceiling", "pin")}
    reg = {}
    cache = {}
    for lg in logs(out_dir):
        sym, sess, f = lg["symbol"], lg["session"], lg["features"]
        if sym not in cache:
            try:
                cache[sym] = [list(b) for b in bars_fn(sym)]
            except Exception:
                cache[sym] = None
        bars = cache[sym]
        if not bars:
            continue
        i = _idx(bars, sess)
        if i is None or i < 60:
            continue
        closes, atr = [b[4] for b in bars], _atr_series(bars)
        a = f.get("atr") or atr[i] or 1
        spot = f.get("spot") or closes[i]
        i0 = _hist(bars, i)
        done = len(bars) - 1 - i >= h
        # regime: the next h sessions' range against the ticker's own normal
        rg = regime(f)
        if rg in ("long gamma", "short gamma"):
            r = reg.setdefault(rg, {"n": 0, "ratios": [], "pending": 0})
            if done:
                seg = bars[i + 1:i + 1 + h]
                got = (max(b[2] for b in seg) - min(b[3] for b in seg)) / (atr[i] or a)
                norm = base_range(bars, atr, i0, i - h, h)
                if norm:
                    r["n"] += 1
                    r["ratios"].append(got / norm)
            else:
                r["pending"] += 1
        # floor and ceiling: held on a closing basis for h sessions?
        for kind, below in (("floor", True), ("ceiling", False)):
            lvl = f.get(kind)
            if lvl is None:
                continue
            dist = (spot - lvl) / a if below else (lvl - spot) / a
            if dist <= 0:
                continue
            if not done:
                res[kind]["pending"] += 1
                continue
            nxt = closes[i + 1:i + 1 + h]
            hit = (min(nxt) >= lvl) if below else (max(nxt) <= lvl)
            p = base_hold(closes, atr, i0, i - h, dist, h, below)
            if p is None:
                continue
            res[kind]["n"] += 1
            res[kind]["hits"] += hit
            res[kind]["expected"] += p
            res[kind]["rows"].append(f"{sym} {sess} {kind} {lvl:g} ({dist:.1f} ATR): {'held' if hit else 'broken'} "
                                     f"(chance {p:.0%})")
        # pins: nearer the pin at its expiry than at the map?
        for pz in f.get("pin_zones") or []:
            exp = str(pz.get("expiry") or "")[:10]
            if not exp or exp <= sess:
                continue
            j = _idx(bars, exp)
            if j is None or j <= i or bars[-1][0] < exp:
                res["pin"]["pending"] += 1
                continue
            off = (pz["strike"] - spot) / a
            if abs(off) < 0.05:
                continue                      # already on the pin: nothing to measure
            hit = abs(closes[j] - pz["strike"]) < abs(spot - pz["strike"])
            p = base_nearer(closes, atr, i0, i - (j - i), off, j - i)
            if p is None:
                continue
            res["pin"]["n"] += 1
            res["pin"]["hits"] += hit
            res["pin"]["expected"] += p
            res["pin"]["rows"].append(f"{sym} {sess} pin {pz['strike']:g} into {exp} ({off:+.1f} ATR): "
                                      f"{'nearer' if hit else 'not nearer'} at expiry (chance {p:.0%})")
    return res, reg, h


def report(out_dir, bars_fn=None, h=None, detail=False):
    res, reg, h = score(out_dir, bars_fn, h)
    lines = [f"MAP SCORECARD (logged maps marked used; next {h} sessions; chance = the same ticker's own history at the "
             "same distance; free)"]
    total = sum(v["n"] for v in res.values()) + sum(r["n"] for r in reg.values())
    for rg in ("long gamma", "short gamma"):
        r = reg.get(rg)
        if not r:
            continue
        if r["n"]:
            avg = sum(r["ratios"]) / r["n"]
            claim = "smaller" if rg == "long gamma" else "larger"
            ok = (avg < 1) if rg == "long gamma" else (avg > 1)
            lines.append(f"- {rg}: {r['n']} map(s): next-{h}-session range {avg:.2f}x the ticker's normal "
                         f"(claim: {claim} than normal) -> {'as claimed' if ok else 'NOT as claimed'}"
                         + (f" · {r['pending']} pending" if r["pending"] else ""))
        else:
            lines.append(f"- {rg}: nothing finished yet · {r['pending']} pending")
    names = {"floor": "floors held (no close below)", "ceiling": "ceilings held (no close above)",
             "pin": "pins attracted (nearer at expiry)"}
    for k, v in res.items():
        if v["n"]:
            edge = v["hits"] - v["expected"]
            lines.append(f"- {names[k]}: {v['hits']}/{v['n']} vs {v['expected']:.1f} expected by chance "
                         f"({edge:+.1f})" + (f" · {v['pending']} pending" if v["pending"] else ""))
        else:
            lines.append(f"- {names[k]}: nothing finished yet" + (f" · {v['pending']} pending" if v["pending"] else ""))
        if detail:
            lines += [f"    {x}" for x in v["rows"]]
    lines.append("Reading: under about 20 finished claims of a kind, a difference from chance means little; maps of the "
                 "same index on nearby days overlap, so they are not independent. A real effect shows as hits clearly "
                 "above chance that persist as maps accumulate." if total else
                 "No finished claims yet: each map needs " + f"{h} sessions after it (pins: until their expiry).")
    return "\n".join(lines)
