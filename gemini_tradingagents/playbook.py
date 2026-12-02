"""Deterministic GEX/VEX read (playbook phase 1c). Pure Python, no model calls.

Turns the map features (gexmap), the volatility state (data.vol_context) and a candidate trade into labels that
`score` can later grade: configuration, alignment, VEX read, phase of the dealer loop, strategy fit, playbook tag,
size tier, reward to the next exhaustion area, warnings and "revisit if" levels.

OBSERVE MODE: the read is shown in the report and stored with the run, but it is not given to the judge and does
not change any verdict. A label becomes a size factor, veto or GO reason only after `score` shows it pays."""
import os
import re

DIP = re.compile(r"pull ?back|dip|oversold|rsi|mean.?revers|revert|bounce|support|reversal", re.I)
TREND = re.compile(r"macd|breakout|break.?out|trend|momentum|crossover|cross|channel|donchian|high", re.I)


def _w(out, code, text):
    out["warnings"].append(text)
    out.setdefault("warning_codes", []).append(code)


def strategy_type(name):
    n = name or ""
    if DIP.search(n):
        return "dip-buy"
    if TREND.search(n):
        return "trend"
    return "other"


def vol_of(vol):
    return ((vol or {}).get("vix") or {}).get("state") or "unknown"


def vex_read(f, vol, layer="middle"):
    """The VEX table: what dealers do below and above spot given the volatility direction."""
    v = ((f or {}).get("vex") or {}).get(layer)
    if not v:
        return None
    vs = vol_of(vol)
    calm = vs in ("falling", "curl down")
    stress = vs in ("rising", "spike")
    out = []
    if v["below"] == "+":
        out.append("+VEX below: support (dealers buy as vol falls)" if calm else
                   "+VEX below: RUG RISK (dealers sell as vol rises)" if stress else "+VEX below: support if vol falls, rug risk if it rises")
    elif v["below"] == "-":
        out.append("-VEX below: fragile floor in calm" if calm else "-VEX below: panic bounces (dealers buy as vol rises)" if stress
                   else "-VEX below: fragile in calm, bounces in panic")
    if v["above"] == "+":
        out.append("+VEX above: resistance melting (breakouts can stick)" if calm else
                   "+VEX above: ceiling thickening (fade breakouts)" if stress else "+VEX above: melts if vol falls, thickens if it rises")
    elif v["above"] == "-":
        out.append("-VEX above: soft ceiling in calm" if calm else "-VEX above: squeeze fuel" if stress
                   else "-VEX above: capped in calm, squeeze fuel in stress")
    return "; ".join(out) or "VEX flat near spot"


def phase(f, vol):
    """Phase of the dealer loop (calm, stress, capitulation, exhaustion, vol crush)."""
    vs = vol_of(vol)
    g = ((f or {}).get("alignment") or {}).get("near", {}).get("label", "")
    gpos, gneg = g.startswith("+GEX"), g.startswith("-GEX")
    if vs == "curl down":
        return "4 exhaustion (vol curling down after a spike)"
    if vs == "spike":
        return "3 capitulation (vol spiking)" if gneg else "2 stress (vol spiking)"
    if vs == "rising":
        return "2 stress (vol rising, short gamma)" if gneg else "2 stress (vol rising)"
    if vs == "falling":
        return "5 vol crush / melt-up (vol falling, long gamma)" if gpos else "5 vol falling"
    return "1 calm (long gamma)" if gpos else "unclear"


def expiry_week(f):
    """Into a large expiry within GD_EXPIRY_WEEK_SESSIONS (5): price tends to drift toward the strike it carries,
    and the pull ends right after it (charm, pinning). One line per King or pin zone whose main expiry is that close."""
    from datetime import date
    from .data import _weekdays_between
    if not f or not f.get("session"):
        return []
    n_max = int(float(os.environ.get("GD_EXPIRY_WEEK_SESSIONS") or 5))
    s = date.fromisoformat(f["session"])
    groups, seen = {}, set()
    items = [(f["king"]["strike"], f["king"].get("expiry"), "King")] + [(p["strike"], p.get("expiry"), "pin") for p in f.get("pin_zones") or []]
    for k, e, what in items:
        if not e or (k, e) in seen:
            continue
        seen.add((k, e))
        try:
            n = _weekdays_between(s, date.fromisoformat(str(e)[:10]))
        except ValueError:
            continue
        if 0 < n <= n_max:
            groups.setdefault((str(e)[:10], n), []).append(f"{what} {k:g}")
    return [f"into {e} ({n} session{'s' if n > 1 else ''}): drift toward the {' and '.join(ws)}; the pull ends after that expiry"
            for (e, n), ws in sorted(groups.items())]


def structure(f, vol):
    """The read that doesn't depend on a trade."""
    if not f:
        return {"available": False, "vol_state": vol_of(vol)}
    return {"available": True, "vol_state": vol_of(vol), "configuration": f["configuration"]["label"],
            "expiry_week": expiry_week(f),
            "alignment_near": f["alignment"]["near"]["label"], "alignment_back": f["alignment"]["back"]["label"],
            "vex_middle": vex_read(f, vol, "middle"), "vex_back": vex_read(f, vol, "back"), "phase": phase(f, vol),
            "king": f["king"], "floor": f["floor"], "ceiling": f["ceiling"]}


def _next_node(f, entry, side):
    """Next significant GEX node in the trade's direction (the next exhaustion area), within the active zone."""
    lvls = sorted({g["strike"] for g in f.get("gatekeepers", [])} | {f["king"]["strike"]} |
                  {x for x in (f.get("floor"), f.get("ceiling")) if x is not None} |
                  {s["upper"] for s in f.get("stacked_nodes", [])} | {s["lower"] for s in f.get("stacked_nodes", [])})
    lo, hi = f["zone"]
    lvls = [k for k in lvls if lo <= k <= hi]
    ahead = [k for k in lvls if (k > entry if side == "long" else k < entry)]
    return (min(ahead) if side == "long" else max(ahead)) if ahead else None


def read(f, vol, cand, bars=None, atr=None):
    """Labels for one candidate trade: {source, side, entry, stop, strategy name}."""
    side = cand.get("side")
    entry, stop = cand.get("entry"), cand.get("stop")
    stype = strategy_type(cand.get("name") or cand.get("source"))
    vs = vol_of(vol)
    out = {"source": cand.get("source"), "side": side, "strategy_type": stype, "vol_state": vs, "warnings": [],
           "warning_codes": [], "revisit_if": []}
    flags = (vol or {}).get("flags") or []
    if any("earnings" in x and "in " in x and "session" in x and "ago" not in x for x in flags):
        _w(out, "earnings", "earnings inside the window: map and backtest less reliable")
    if any("after monthly expiry" in x for x in flags):
        _w(out, "post_expiry", "just after monthly expiry: alignment often unreliable")
    if not f or side not in ("long", "short"):
        out.update(fit="no map" if not f else "no direction", playbook="none", size_tier="n/a", reward_r=None)
        return out
    atr = atr or f["atr"]
    long_ = side == "long"
    cfg = f["configuration"]
    below = (cfg.get("below") or {}).get("sign")
    above = (cfg.get("above") or {}).get("sign")
    al = f["alignment"]["near"]["label"]
    vb = ((f.get("vex") or {}).get("middle") or {}).get("below")
    va = ((f.get("vex") or {}).get("middle") or {}).get("above")
    stress = vs in ("rising", "spike")
    # warnings
    if long_ and vb == "+" and stress:
        _w(out, "rug_risk", "rug risk: +VEX below spot with vol rising (dealers sell); cut fast")
    if long_ and vs == "spike" and f.get("floor") is not None:
        _w(out, "vol_spike", "vol-spike override: back-end vanna can break the +GEX floor")
    for s in f.get("stacked_nodes", []):
        if long_ and s["type"].startswith("rug") and s["upper"] <= (entry or f["spot"]) and (entry or f["spot"]) - s["lower"] <= 1.5 * atr:
            _w(out, "on_rug", f"sitting on a rug: +GEX {s['upper']:g} over -GEX {s['lower']:g}; stop belongs below {s['lower']:g}")
    if long_ and below == "-" and above == "+":
        _w(out, "trap", "trap configuration (-GEX below / +GEX above): dealers sell the lower edge")
    if not f["king"]["in_zone"]:
        _w(out, "king_dormant", f"King {f['king']['strike']:g} is dormant (outside the active zone)")
    chase = False
    if bars and len(bars) > 21 and stype == "trend":
        hi20 = max(b[2] for b in bars[-21:-1])
        lo20 = min(b[3] for b in bars[-21:-1])
        chase = bars[-1][4] > hi20 if long_ else bars[-1][4] < lo20
        if chase:
            _w(out, "chase", "chase: the signal fires on a fresh 20-day breakout; wait for the re-test (playbook C)")
    # fit
    if long_:
        if al.startswith("-GEX / -VEX"):
            fit = "against (-GEX/-VEX: mean reversion fails)" if stype == "dip-buy" else "supported (momentum regime)"
        elif stype == "dip-buy":
            if below == "-" and vs not in ("curl down",):
                fit = "against (no dealer support below)"
            elif al.startswith("+GEX / +VEX") and not stress:
                fit = "supported (+GEX/+VEX, calm)"
            elif al.startswith("-GEX / +VEX") and vs == "curl down":
                fit = "supported (panic-low template, vol curling down)"
            elif al.startswith("+GEX / -VEX"):
                fit = "caution (+GEX/-VEX: breaks tend to run)"
            elif stress:
                fit = "caution (vol rising)"
            else:
                fit = "neutral"
        elif stype == "trend":
            if stress:
                fit = "caution (breakouts fail when vol rises)"
            elif va == "+" and vs in ("falling", "mixed", "curl down"):
                fit = "supported (+VEX above melting in calm)"
            elif al.startswith("+GEX / +VEX"):
                fit = "caution (pin regime: breakouts fade)"
            else:
                fit = "neutral"
        else:
            fit = "neutral"
    else:   # shorts: mirror the main cases
        if al.startswith("-GEX / -VEX") or (vs in ("rising", "spike") and below == "-"):
            fit = "supported (pro-cyclical downside)"
        elif al.startswith("+GEX / +VEX") and not stress:
            fit = "against (dealers buy dips)"
        else:
            fit = "neutral"
    out["fit"] = fit
    # playbook tag
    tag = "none"
    if long_:
        # a pit: a negative-GEX strike at or just below spot (never one above it)
        neg_below = [p for p in f.get("polarity_levels", []) if p["below_sign"] == "-"
                     and p["between"][0] <= f["spot"] and f["spot"] - p["between"][0] <= atr]
        pos_floor_near = f.get("floor") is not None and 0 <= f["spot"] - f["floor"] <= 1.0 * atr
        flip_below = [p for p in f.get("polarity_levels", []) if p["below_sign"] == "-" and p["above_sign"] == "+"
                      and 0 <= f["spot"] - p["between"][1] <= atr]
        if stype != "trend" and vs == "curl down" and al.startswith("-GEX / +VEX"):
            tag = "D panic bounce"
        elif stype != "trend" and vs == "curl down" and (below == "-" or neg_below):
            tag = "A pit reversal"
        elif stype != "trend" and pos_floor_near and vs in ("falling", "mixed", "curl down"):
            tag = "B shelf drift"
        elif flip_below and not chase:
            tag = "C polarity pullback"
    out["playbook"] = tag
    # shelf life: a floor or King that lives mostly in the front week fades after it expires
    sl = f.get("shelf_life") or {}
    shelf_fades = False
    if long_:
        said = set()
        for name in ("floor", "king"):
            x = sl.get(name)
            if x and x["expiring"] and abs(x["strike"] - f["spot"]) <= 2 * atr:
                shelf_fades = True
                if x["strike"] in said:  # floor and King at one strike: one warning, both codes
                    out.setdefault("warning_codes", []).append(f"{name}_expiring")
                    continue
                said.add(x["strike"])
                other = sl.get("king") if name == "floor" else None
                who = "floor and King" if other and other["expiring"] and other["strike"] == x["strike"] else name
                fa = f.get("floor_after_front")
                _w(out, f"{name}_expiring", f"{who} {x['strike']:g} is mostly front-week GEX ({x['after_front_k']:,.0f}K after "
                   f"this week's expiries): it supports only until then; floor after: {'none' if fa is None else format(fa, 'g')}")
        fl = f.get("floor")
        if tag == "B shelf drift" and fl is not None and f["spot"] - fl > 0.5 * atr:
            _w(out, "not_at_shelf", f"price is {(f['spot'] - fl) / atr:.1f} ATR above the floor {fl:g}: the B entry is a tap of the floor, not here")
    min_rr = float(os.environ.get("GD_MIN_REWARD_RISK") or 1.5)
    st_ = cand.get("stop")
    for p in f.get("air_pockets") or []:
        if st_ is not None and p["from"] <= float(st_) <= p["to"]:
            _w(out, "stop_in_air_pocket", f"stop {float(st_):g} sits inside the air pocket {p['from']:g}-{p['to']:g}: price moves fast "
               "there, so the stop may fill well past its level (put it beyond the pocket or size smaller)")
    # reward to the next exhaustion area
    nxt = _next_node(f, entry or f["spot"], side)
    out["next_node"] = nxt
    if nxt is not None and entry and stop and entry != stop:
        out["reward_r"] = round(abs(nxt - entry) / abs(entry - stop), 2)
    else:
        out["reward_r"] = None
    # size tier (observe only; would multiply the desk's size and stay under its hard limit)
    key_in_zone = f.get("floor") is not None if long_ else f.get("ceiling") is not None
    if not key_in_zone:
        tier = "speculative (no significant node in the active zone)"
    elif (fit.startswith("supported") and f["king"]["in_zone"] and not stress and tag in ("A pit reversal", "B shelf drift")
          and not shelf_fades and (out["reward_r"] or 0) >= min_rr):
        tier = "aggressive (King in zone, vol aligned, pullback entry)"
    elif fit.startswith("supported"):
        tier = "standard"
    elif fit.startswith("against"):
        tier = "none"
    else:
        tier = "reduced"
    if tier.startswith(("aggressive", "standard")) and out["reward_r"] is not None and out["reward_r"] < 1.0:
        tier = f"reduced (only {out['reward_r']:g}R to the next node)"
    out["size_tier"] = tier
    # revisit-if levels
    if long_ and stress:
        out["revisit_if"].append("VIX curls down (two closes under its 5-day peak)")
    for p in f.get("polarity_levels", [])[:2]:
        if p["between"][0] > f["spot"] and p["below_sign"] == "-" and p["above_sign"] == "+":
            out["revisit_if"].append(f"close above polarity level {p['between'][1]:g} (into +GEX)")
    if f.get("floor") is not None and long_:
        out["revisit_if"].append(f"daily low taps the floor {f['floor']:g} and closes above it")
    return out


def text(structure_read, reads):
    s = structure_read
    if not s.get("available"):
        head = [f"- no usable map; volatility state: {s.get('vol_state')}"]
    else:
        head = [f"- volatility: {s['vol_state']} · phase: {s['phase']}",
                f"- configuration: {s['configuration']} · alignment near-term {s['alignment_near']}, back {s['alignment_back']}",
                f"- VEX (8-30d): {s['vex_middle'] or 'n/a'}" + (f" · VEX (31-90d): {s['vex_back']}" if s.get("vex_back") else "")]
        head += [f"- expiry week: {x}" for x in s.get("expiry_week") or []]
    body = []
    for r in reads:
        line = (f"- **{r['source']}** ({r['side']}, {r['strategy_type']}): fit **{r.get('fit')}** · playbook {r.get('playbook')} · "
                f"size tier {r.get('size_tier')}")
        if r.get("reward_r") is not None:
            line += f" · {r['reward_r']}R to the next node {r['next_node']:g}"
        body.append(line)
        body += [f"    - warning: {w}" for w in r.get("warnings", [])]
        body += [f"    - revisit if: {x}" for x in r.get("revisit_if", [])]
    return "\n".join(head + (body or ["- no candidate trade this run"]))


LABEL_COLUMNS = ["phase", "configuration", "alignment", "fit", "playbook", "size_tier", "reward_r", "warnings", "market"]


def labels(structure_read, trade_read=None):
    """Flat, short labels for journal.csv / shadow.csv, so `score` can group outcomes by them."""
    s = structure_read or {}
    t = trade_read or {}
    first = lambda x: (x or "").split(" (")[0]
    return {"phase": (s.get("phase") or "").split(" ")[0] if s.get("available") else "",
            "configuration": s.get("configuration", "") if s.get("available") else "",
            "alignment": s.get("alignment_near", "") if s.get("available") else "",
            "fit": first(t.get("fit")), "playbook": (t.get("playbook") or "").split(" ")[0] if t else "",
            "size_tier": first(t.get("size_tier")), "reward_r": "" if t.get("reward_r") is None else t["reward_r"],
            "warnings": "|".join(t.get("warning_codes") or []), "market": s.get("market", "")}
