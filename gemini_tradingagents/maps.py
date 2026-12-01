"""`map`: read today's GEX/VEX screenshots without a full desk run (one reader call per image, about $0.25 each), log
the map, and compare it with the previous one.

Why a log: the playbook separates real positioning from hedges by how a node changes from day to day. A significant
node that grows about 30% overnight is being added to; one that shrinks as price approaches is being closed out; a
floor that lives in the front week fades after its expiry. Comparisons use only expiries that are still open today,
so an expiry rolling off is reported as roll-off, not as a node shrinking.

Logs: reports/maps/SYMBOL/SESSION.json (cells, features, read) and SESSION.md (what was printed). A saved `watch`
state for the symbol gets the new levels, so tomorrow's `watch` checks today's floor, pit and polarity levels.
"""
import json
import os
from datetime import date
from pathlib import Path

from . import data, gexmap, options_map, playbook


def _env(k, d):
    try:
        return float(os.environ.get(k) or d)
    except ValueError:
        return float(d)


def map_dir(out_dir, sym):
    return Path(out_dir) / "maps" / sym.upper()


def _net(cells, kind, alive_from=None):
    """Net value per strike across expiries (only expiries on or after alive_from, when given)."""
    out = {}
    for c in cells or []:
        if c.get("kind") != kind:
            continue
        try:
            k, v = float(c["strike"]), float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            continue
        e = str(c.get("expiry") or "")[:10]
        if alive_from and e and e < alive_from:
            continue
        out[k] = out.get(k, 0.0) + v
    return out


def previous(out_dir, sym, session):
    d = map_dir(out_dir, sym)
    olds = sorted(p for p in d.glob("*.json") if p.stem < session) if d.is_dir() else []
    return json.loads(olds[-1].read_text(encoding="utf-8")) if olds else None


def changes(prev, cur):
    """Day-over-day changes of significant GEX nodes (and the VEX at them), on expiries still open in `cur`."""
    if not prev or not cur.get("features"):
        return ["no earlier map logged: changes start with the next map"]
    f = cur["features"]
    today = cur["session"]
    lo, hi = f["zone"]
    g_now, g_old = _net(cur["cells"], "GEX"), _net(prev.get("cells"), "GEX", alive_from=today)
    g_old_all = _net(prev.get("cells"), "GEX")
    v_now, v_old = _net(cur["cells"], "VEX"), _net(prev.get("cells"), "VEX", alive_from=today)
    king = abs(f["king"]["value_k"]) or 1.0
    sig = _env("GD_NODE_SIG", 0.33) * king
    grow = _env("GD_NODE_GROWTH", 0.30)
    out = [f"vs the map of {prev['session']} (spot {prev.get('spot')} -> {cur['spot']}); compared on expiries still open today"]
    rolled = sorted({str(c.get("expiry"))[:10] for c in prev.get("cells") or [] if str(c.get("expiry"))[:10] < today})
    if rolled:
        gone = sum(abs(g_old_all.get(k, 0) - g_old.get(k, 0)) for k in g_old_all)
        out.append(f"rolled off since then: {', '.join(rolled)} ({gone:,.0f}K of GEX across strikes)")
    rows = []
    for k in sorted(set(g_now) | set(g_old)):
        if not (lo <= k <= hi):
            continue
        a, b = g_old.get(k, 0.0), g_now.get(k, 0.0)
        if max(abs(a), abs(b)) < sig:
            continue
        tag = None
        if a and b and (a > 0) != (b > 0):
            tag = f"FLIPPED {'+' if a > 0 else '-'} to {'+' if b > 0 else '-'}"
        elif abs(a) < sig <= abs(b):
            tag = "NEW significant node"
        elif abs(b) < sig <= abs(a):
            tag = "faded below significant"
        elif a and abs(b) >= abs(a) * (1 + grow):
            tag = f"GROWING {abs(b) / abs(a) - 1:+.0%} (real positioning)"
        elif a and abs(b) <= abs(a) * (1 - grow):
            near = abs(k - cur["spot"]) <= f["atr"]
            tag = f"SHRINKING {abs(b) / abs(a) - 1:+.0%}" + (" as price approaches (being closed out)" if near else "")
        if tag:
            vv = v_now.get(k, 0.0) - v_old.get(k, 0.0)
            rows.append(f"  {k:g}: GEX {a:,.0f}K -> {b:,.0f}K · {tag}" + (f" · VEX change {vv:+,.0f}K" if vv else ""))
    out += rows or ["  no significant node grew, shrank, flipped or appeared by the thresholds"]
    pf = prev.get("features") or {}
    for name in ("floor", "ceiling"):
        if pf.get(name) != f.get(name):
            out.append(f"{name} moved: {pf.get(name)} -> {f.get(name)}")
    if (pf.get("king") or {}).get("strike") != f["king"]["strike"]:
        out.append(f"King moved: {(pf.get('king') or {}).get('strike')} -> {f['king']['strike']}")
    return out


def update_watch_state(out_dir, sym, gmap):
    from .watch import _levels, read_levels, state_dir
    p = state_dir(out_dir) / f"{sym.upper()}.json"
    if not p.exists():
        return False
    st = json.loads(p.read_text(encoding="utf-8"))
    st["read"] = read_levels({"options_map": gmap})
    st["gex"] = _levels(gmap)
    st["map_logged"] = gmap.get("session")
    p.write_text(json.dumps(st, indent=1), encoding="utf-8")
    return True


def run_map(llm, sym, paths, as_of=None, out_dir="reports", bars=None, vix_closes=None):
    """Read, log and compare. Returns the printed text."""
    from .watch import finished_bars
    sym = sym.upper()
    bars = bars if bars is not None else finished_bars(sym, data.daily_bars(sym))[0]
    m = data.metrics(bars)
    gmap, stage = options_map.read(llm, sym, m.get("last_close"), paths, (), as_of, last_bar_date=m.get("date"), atr=m.get("atr14"))
    if not gmap:
        err = (stage or {}).get("stderr") or ""
        return (f"{sym}: map not read ({(stage or {}).get('status', 'no images')})" + (f"\n  error: {err[:400]}" if err else "")
                + ("\n  (a timeout or a cut-off answer usually means too many cells: try GD_GEX_WINDOW_PCT=5 or a "
                   "screenshot with fewer expiries)" if err else ""))
    if vix_closes is None:
        try:
            vix_closes = [b[4] for b in finished_bars(data.VIX, list(data.vix_bars()))[0]]
        except Exception:
            vix_closes = None
    vol = data.vol_context(bars, vix_closes, None)
    f = gmap.get("features")
    session = gmap.get("session") or m.get("date") or date.today().isoformat()
    cur = {"symbol": sym, "session": session, "as_of": gmap.get("as_of"), "spot": m.get("last_close"), "atr": m.get("atr14"),
           "use": gmap.get("use"), "warnings": gmap.get("warnings"), "cells": gmap.get("cells"), "features": f,
           "vol_state": playbook.vol_of(vol)}
    prev = previous(out_dir, sym, session)
    lines = [f"# {sym} map · session {session} · as of {gmap.get('as_of')} · spot {m.get('last_close'):.2f} · ATR {m.get('atr14'):.2f}",
             "", "Status: " + ("used" if gmap.get("use") else "NOT USED") + ("" if not gmap.get("warnings") else
                                                                          " · " + " · ".join(gmap["warnings"])), "",
             "```", options_map.as_text({**gmap, "use": True}), "```", "",
             "## GEX/VEX read (observe mode)", playbook.text(playbook.structure(f, vol), []), "",
             "## Changes since the last logged map", *changes(prev, cur)]
    if gmap.get("use") and update_watch_state(out_dir, sym, gmap):
        lines += ["", f"`watch` state for {sym} updated with these levels (floor, pit, polarity, GEX strikes)."]
    lines += ["", "## Cost", llm.usage.table()]
    d = map_dir(out_dir, sym)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.json").write_text(json.dumps(cur, indent=1), encoding="utf-8")
    text = "\n".join(lines)
    (d / f"{session}.md").write_text(text + "\n", encoding="utf-8")
    return text
