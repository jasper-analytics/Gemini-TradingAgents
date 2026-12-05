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


def _net(cells, kind, alive_from=None, keep=()):
    """Net value per strike across expiries. With alive_from (a session date), expiries on or before it are left out
    (they expired by that session's close) unless they are in `keep` (expiries the current map still shows)."""
    out = {}
    for c in cells or []:
        if c.get("kind") != kind:
            continue
        try:
            k, v = float(c["strike"]), float(c["value_k"])
        except (KeyError, TypeError, ValueError):
            continue
        e = str(c.get("expiry") or "")[:10]
        if alive_from and e and e <= alive_from and e not in keep:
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
    keep = {str(c.get("expiry"))[:10] for c in cur.get("cells") or []}
    g_now, g_old = _net(cur["cells"], "GEX"), _net(prev.get("cells"), "GEX", alive_from=today, keep=keep)
    g_old_all = _net(prev.get("cells"), "GEX")
    v_now, v_old = _net(cur["cells"], "VEX"), _net(prev.get("cells"), "VEX", alive_from=today, keep=keep)
    king = abs(f["king"]["value_k"]) or 1.0
    sig = _env("GD_NODE_SIG", 0.33) * king
    grow = _env("GD_NODE_GROWTH", 0.30)
    out = [f"vs the map of {prev['session']} (spot {prev.get('spot')} -> {cur['spot']}); compared on expiries still open today"]
    rolled = sorted({str(c.get("expiry"))[:10] for c in prev.get("cells") or []
                     if str(c.get("expiry"))[:10] <= today and str(c.get("expiry"))[:10] not in keep})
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
    return run_map_info(llm, sym, paths, as_of, out_dir, bars, vix_closes)[0]


def run_map_info(llm, sym, paths, as_of=None, out_dir="reports", bars=None, vix_closes=None):
    """As run_map, plus a short summary dict for `daily`."""
    from .watch import finished_bars
    sym = sym.upper()
    bars = bars if bars is not None else finished_bars(sym, data.daily_bars(sym))[0]
    m = data.metrics(bars)
    from . import autocrop
    paths, crop_notes, ranges = autocrop.prepare(sym, paths, m.get("last_close"),
                                                 options_map.window_for(sym, m.get("last_close"), m.get("atr14")), out_dir,
                                                 with_ranges=True)
    gmap, stage = options_map.read(llm, sym, m.get("last_close"), paths, (), as_of, last_bar_date=m.get("date"), atr=m.get("atr14"),
                                   ranges=ranges)
    if gmap is not None and crop_notes:
        gmap["warnings"] = list(gmap.get("warnings") or []) + crop_notes
    if not gmap:
        err = (stage or {}).get("stderr") or ""
        return ((f"{sym}: map not read ({(stage or {}).get('status', 'no images')})" + (f"\n  error: {err[:400]}" if err else "")
                + ("\n  (a timeout or a cut-off answer usually means too many cells: try GD_GEX_WINDOW_PCT=5 or a "
                   "screenshot with fewer expiries)" if err else "")),
                {"symbol": sym, "ok": False, "reason": (stage or {}).get("status", "no images") + (f": {err[:200]}" if err else "")})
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
           "window_pct": gmap.get("window_pct"),
           "vol_state": playbook.vol_of(vol)}
    prev = previous(out_dir, sym, session)
    ch = changes(prev, cur)
    lines = [f"# {sym} map · session {session} · as of {gmap.get('as_of')} · spot {m.get('last_close'):.2f} · ATR {m.get('atr14'):.2f}",
             "", "Status: " + ("used" if gmap.get("use") else "NOT USED") + ("" if not gmap.get("warnings") else
                                                                          " · " + " · ".join(gmap["warnings"])), "",
             "```", options_map.as_text({**gmap, "use": True}), "```", "",
             "## GEX/VEX read (observe mode)", playbook.text(playbook.structure(f, vol), []), "",
             "## Changes since the last logged map", *ch]
    pfile = None
    if f:
        from . import paths
        try:
            pfile = paths.write(map_dir(out_dir, sym) / f"{session}-paths.html", sym, bars, f, gmap.get("cells"), playbook.vol_of(vol))
        except Exception as e:      # a picture is extra: never lose the map over it
            lines += ["", f"(path chart not drawn: {str(e)[:120]})"]
    if pfile:
        lines += ["", f"Path chart: {pfile}"]
    if gmap.get("use") and update_watch_state(out_dir, sym, gmap):
        lines += ["", f"`watch` state for {sym} updated with these levels (floor, pit, polarity, GEX strikes)."]
    lines += ["", "## Cost", llm.usage.table()]
    d = map_dir(out_dir, sym)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.json").write_text(json.dumps(cur, indent=1), encoding="utf-8")
    text = "\n".join(lines)
    (d / f"{session}.md").write_text(text + "\n", encoding="utf-8")
    from . import market
    return text, {"symbol": sym, "ok": True, "use": gmap.get("use"), "warnings": gmap.get("warnings") or [], "changes": ch,
                  "summary": market.summarize(cur), "expiry_week": playbook.expiry_week(f) if f else [],
                  "log": str(d / f"{session}.md"), "paths": pfile, "cur": cur, "bars": bars}


def heatmap_dirs(out_dir):
    """Where screenshots are looked for: GD_HEATMAP_DIR if set, else <out_dir>/heatmaps, then <out_dir> itself."""
    first = os.environ.get("GD_HEATMAP_DIR") or str(Path(out_dir) / "heatmaps")
    return [Path(first).expanduser(), Path(out_dir)]


def find_pairs(out_dir):
    """{SYMBOL: [gex file, vex file]} from screenshots named <symbol>-gex.<ext> and <symbol>-vex.<ext>, looked for in
    the heatmaps folder first, then in out_dir; a ticker found in the heatmaps folder wins."""
    out = {}
    for d in reversed(heatmap_dirs(out_dir)):   # out_dir first, so the heatmaps folder overwrites it
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*-gex.*")):
            if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                continue
            sym = p.name[:-len("-gex" + p.suffix)]
            v = next((q for q in d.glob(f"{sym}-vex.*") if q.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")), None)
            if v:
                out[sym.upper()] = [str(p), str(v)]
    return out


def daily(llm, session, out_dir="reports", time_et="16:00", symbols=None, now=None, run=None, watch_fn=None, bars_fn=None,
          progress=None):
    """The morning routine: `map` for every screenshot pair in out_dir (or the given symbols), up to
    GD_DAILY_WORKERS (4) at a time and until GD_DAILY_BUDGET (10 USD, list price) is spent; then `watch`; then the HTML
    report (reports/daily/<session>.html). Screenshots not changed in the last GD_DAILY_MAX_AGE_HOURS (20) are skipped:
    they are probably an older day's files. Tickers mapped in the last 7 days but not today get a tab from their last map."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from . import data, market, report
    run = run or run_map_info
    pairs = find_pairs(out_dir)
    if symbols:
        pairs = {s: p for s, p in pairs.items() if s in {x.upper() for x in symbols}}
    if not pairs:
        return f"No screenshot pairs found in {' or '.join(str(d) + '/' for d in heatmap_dirs(out_dir))} (name them <ticker>-gex.webp and <ticker>-vex.webp)."
    max_age = float(os.environ.get("GD_DAILY_MAX_AGE_HOURS") or 20) * 3600
    budget = float(os.environ.get("GD_DAILY_BUDGET") or 10)
    workers = max(1, int(float(os.environ.get("GD_DAILY_WORKERS") or 4)))
    now = now or time.time()
    spent = lambda: sum(r[4] for r in llm.usage.rows) if hasattr(llm, "usage") else 0.0
    cost0 = spent()
    out = [f"# Daily · session {session} · maps as of {session} {time_et} ET", ""]
    skipped, fresh = [], {}
    for sym in report.order(list(pairs)):
        files = pairs[sym]
        stale = [Path(f).name for f in files if now - Path(f).stat().st_mtime > max_age]
        if stale:
            skipped.append(f"{sym} (screenshot not updated)")
            out.append(f"## {sym}: SKIPPED, {', '.join(stale)} not updated in the last {max_age / 3600:g} hours")
        else:
            fresh[sym] = files
    infos, todo = {}, list(fresh)
    if progress and todo:
        progress(f"Reading {len(todo)} map pair(s), up to {workers} at a time: {', '.join(todo)}. "
                 "A cropped map takes a few minutes; one read in 3 strike bands can take 20-30.")
    while todo:
        if spent() - cost0 >= budget:
            skipped += [f"{s} (daily budget ${budget:g} reached)" for s in todo]
            out += [f"## {s}: SKIPPED, daily budget ${budget:g} reached" for s in todo]
            break
        batch, todo = todo[:workers], todo[workers:]

        def one(sym):
            t0 = time.time()
            try:
                res = sym, run(llm, sym, fresh[sym], f"{session} {time_et} ET", out_dir)[1], None
            except Exception as e:
                res = sym, None, e
            if progress:
                ok = res[2] is None and (res[1] or {}).get("ok")
                why = "" if ok else f" ({str(res[2])[:120] if res[2] is not None else (res[1] or {}).get('reason') or 'no reason given'})"
                progress(f"  {sym}: {'read' if ok else 'not read'}{why} in {(time.time() - t0) / 60:.1f} min · reader cost so far "
                         f"${spent() - cost0:.2f}")
            return res
        with ThreadPoolExecutor(max_workers=len(batch)) as ex:
            for sym, info, err in ex.map(one, batch):
                if err is not None:
                    out.append(f"## {sym}: failed ({str(err)[:200]})")
                elif not info.get("ok"):
                    out.append(f"## {sym}: map not read ({info.get('reason') or 'no reason given'}); "
                               f"retry this one with: gemini-tradingagents map {sym} --gex <gex file> --gex <vex file> "
                               f"--gex-asof \"{session} {time_et} ET\"")
                else:
                    infos[sym] = info
    for sym in report.order(list(infos)):
        info = infos[sym]
        x = info.get("summary") or {}
        g_ = lambda v: "none" if v is None else format(v, "g")
        head = f"## {sym}" + (f": {x.get('regime')} · King {g_(x.get('king'))} · floor {g_(x.get('floor'))} · ceiling {g_(x.get('ceiling'))}" if x else "")
        if sym.upper() in options_map.VOL_INDEXES:
            head = f"## {sym}: read as VIX positioning (see the market backdrop below)"
        out.append(head + ("" if info.get("use") else " · NOT USED"))
        out += [f"  ! {w}" for w in info.get("warnings") or []]
        out += [f"  expiry week: {w}" for w in info.get("expiry_week") or []]
        out += ["  " + c.strip() for c in info.get("changes") or []]
    # tickers mapped recently but not today: a tab from their last map
    infos.update(infos_from_logs(out_dir, session, exclude=set(infos), bars_fn=bars_fn))
    b = market.backdrop(out_dir, session)
    out += ["", "## Market backdrop", market.text(b)]
    br = _branch(out_dir, session, bars_fn)
    if br:
        from . import branch as branch_
        out += ["", "## Market branch"] + [x[2:] for x in branch_.text(br)]
    out += ["", f"Reader cost today: ${spent() - cost0:.2f} (list price, budget ${budget:g})"]
    wtxt = (watch_fn or _watch)(out_dir)
    if (Path(out_dir) / "options.csv").exists() and watch_fn is None:   # prop options ideas: re-price at the bid
        try:
            from .optrade import mark
            wtxt += "\n\n" + mark(out_dir)
        except Exception as e:
            wtxt += f"\n\n(options not marked: {str(e)[:160]})"
    try:
        rpath = report.write(out_dir, session, infos, wtxt, b, skipped, br, _scenarios(out_dir, session, bars_fn))
        out += [f"Report: {rpath}  (open it in your browser)"]
    except Exception as e:
        out += [f"(report not written: {str(e)[:200]})"]
    out += ["", wtxt]
    return "\n".join(out)


def infos_from_logs(out_dir, session, exclude=(), bars_fn=None):
    """Report entries built from logged maps (no reading): each ticker's newest map up to 7 days before session,
    marked stale when it is not from session itself."""
    from . import data, market
    from .watch import finished_bars
    bars_fn = bars_fn or (lambda s: finished_bars(s, data.daily_bars(s))[0])
    out = {}
    mroot = Path(out_dir) / "maps"
    for d in (sorted(mroot.iterdir()) if mroot.is_dir() else []):
        sym = d.name
        if sym in exclude or not d.is_dir():
            continue
        log = market.latest(out_dir, sym, session)
        if not log or not log.get("features"):
            continue
        from . import gexmap, options_map
        stale = log["session"] != session
        expired = 0
        if stale:       # an older map: options that have expired since are gone, and so are the levels they made
            alive = [c for c in log["cells"] if str(c.get("expiry"))[:10] > session]
            size = lambda cs: sum(abs(float(c.get("value_k") or 0)) for c in cs if c.get("kind") == "GEX")
            total = size(log["cells"])
            expired = round(100 * (1 - size(alive) / total)) if total else 0     # share of the map's GEX now expired
            log["cells"] = alive
        try:            # recompute with today's rules (free): features depend only on the logged cells
            w = log.get("window_pct") or options_map.window_for(sym, log["spot"], log["atr"])
            f_ = gexmap.features(log["cells"], log["spot"], log["session"], log["atr"], window_pct=w) if log["cells"] else None
            log["features"] = f_ if (f_ or stale) else log["features"]
        except Exception:
            if stale:
                log["features"] = None
        try:
            allbars = bars_fn(sym)
        except Exception:
            continue
        upto = [b for b in allbars if b[0] <= session]
        last_close = upto[-1][4] if upto else None
        bars = [b for b in allbars if b[0] <= log["session"]] or allbars      # the chart ends on the map's session
        if not log.get("features") and not stale:
            continue
        try:
            summ = market.summarize(log) if log.get("features") else None
        except (KeyError, TypeError):
            summ = None
        out[sym] = {"cur": log, "bars": bars, "summary": summ, "stale": stale,
                    "last_close": last_close, "expired": expired,
                    "warnings": log.get("warnings") or [],
                    "changes": changes(previous(out_dir, sym, log["session"]), log) if log.get("features") else [],
                    "expiry_week": playbook.expiry_week(log["features"]) if log.get("features") else [], "use": log.get("use")}
    return out


def rebuild(session, out_dir="reports", bars_fn=None, watch_fn=None):
    """`report SESSION`: rebuild reports/daily/<session>.html from the logged maps, without reading any screenshot."""
    from . import market, report
    infos = infos_from_logs(out_dir, session, bars_fn=bars_fn)
    if not infos:
        return f"No logged maps up to 7 days before {session} in {out_dir}/maps/."
    wtxt = (watch_fn or _watch)(out_dir)
    if (Path(out_dir) / "options.csv").exists() and watch_fn is None:   # prop options ideas: re-price at the bid
        try:
            from .optrade import mark
            wtxt += "\n\n" + mark(out_dir)
        except Exception as e:
            wtxt += f"\n\n(options not marked: {str(e)[:160]})"
    p = report.write(out_dir, session, infos, wtxt, market.backdrop(out_dir, session), (), _branch(out_dir, session, bars_fn),
                     _scenarios(out_dir, session, bars_fn))
    return f"Report rebuilt from {len(infos)} logged map(s), no model calls: {p}"


def _branch(out_dir, session, bars_fn=None):
    """The market branch on session (free; None without a recent VIX map)."""
    from . import branch, data
    try:
        return branch.state(out_dir, session, bars_fn or data.daily_bars)
    except Exception:
        return None


def _scenarios(out_dir, session, bars_fn=None):
    """The scenarios' checklists on session (free)."""
    from . import data, scenario
    try:
        return scenario.evaluate_all(out_dir, session, bars_fn or data.daily_bars)
    except Exception:
        return []


def _watch(out_dir):
    from .watch import watch
    return watch(out_dir)
