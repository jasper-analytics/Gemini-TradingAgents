"""Scenarios: a path you write down in advance, checked every morning against closes and maps (free, no model calls).

A scenario is a JSON file in reports/scenarios/ (GD_SCENARIO_DIR). It holds:
  checks  conditions on SPX, QQQ, the VIX or any ticker, each with an optional date window and an optional `after`
          (another check that must be met first). Kinds:
            close_above / close_below   a daily close past `level` (`n` closes in a row when n > 1)
            high_above / low_below      an intraday touch (the day's high or low past `level`)
            map_at_least                the latest map (on or after `from`) has net GEX of at least `min_m` million (by
                                        size) at `strike`
  breaks  checks that end the scenario when met
  plays   what to do when `when` (a list of check ids) are all met: instrument (shares, call, put), the stop as an index
          close past a level, a target level, and a time stop. Entry is the next session's open. Optional:
            exit_if   extra close conditions on other symbols that also end the play (e.g. a VIX close below 20)
            group     plays in one group are alternatives: the first to trigger is taken, the rest are skipped
            spread    a debit spread to show in the sizing, e.g. "135/120"
            strike    the strike to buy for a single option, e.g. "280" (shown in the sizing)
            budget    USD for the play, when less than the position cap

Everything is recomputed from the bars each time, so the record never drifts: a check is met on the first date it
holds (inside its window, after its `after` check). A play's outcome is followed on the underlying: stop on a close
past the stop level, target on a touch, else the time stop's close. Option prices are not modelled; the options
translator (`options ... --dry`) sizes the contract on the day. Observe mode: nothing is ordered.
"""
import json
import os
from pathlib import Path

KINDS = ("close_above", "close_below", "high_above", "low_below", "map_at_least")


def scen_dir(out_dir):
    return Path(os.environ.get("GD_SCENARIO_DIR") or Path(out_dir) / "scenarios")


def load(out_dir):
    out = []
    d = scen_dir(out_dir)
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            out.append({"id": p.stem, "name": p.stem, "error": f"not read ({str(e)[:80]})"})
            continue
        s.setdefault("id", p.stem)
        out.append(s)
    return out


def _bars_for(sym, bars_fn, cache, asof):
    if sym not in cache:
        try:
            from .watch import finished_bars
            cache[sym] = [list(b) for b in finished_bars(sym, [list(b) for b in bars_fn(sym)])[0] if b[0] <= asof]
        except Exception:
            cache[sym] = []
    return cache[sym]


def _map_value(out_dir, sym, strike, start, asof):
    """(net GEX in millions at strike, map session) from the newest map of sym in [start, asof]."""
    d = Path(out_dir) / "maps" / sym
    logs = sorted(p for p in d.glob("*.json") if start <= p.stem <= asof) if d.is_dir() else []
    if not logs:
        return None, None
    try:
        log = json.loads(logs[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    v = sum(float(c.get("value_k") or 0) for c in log.get("cells") or []
            if c.get("kind") == "GEX" and float(c.get("strike", -1)) == float(strike) and str(c.get("expiry"))[:10] > log["session"])
    return v / 1000, log["session"]


def check_one(c, bars, met_dates, out_dir, asof):
    """(date met or None, detail)."""
    k, lvl = c.get("kind"), c.get("level")
    if c.get("after") and not met_dates.get(c["after"]):
        return None, f"waits for: {c['after']}"
    start, after = c.get("from") or "", met_dates.get(c.get("after")) or ""
    until = c.get("until") or "9999"
    if k == "map_at_least":
        v, sess = _map_value(out_dir, c["sym"], c["strike"], c.get("from") or "", asof)
        if v is None:
            return None, "no map yet"
        ok = abs(v) >= float(c.get("min_m", 0))
        return (sess if ok else None), f"{c['strike']:,g}: {v:+.1f}M on the {sess} map"
    n = int(c.get("n") or 1)
    win = [b for b in bars if b[0] >= start and b[0] > after and b[0] <= until]
    last = None
    for i, b in enumerate(win):
        if k in ("close_above", "close_below"):
            run = [x[4] for x in win[max(0, i - n + 1):i + 1]]
            if len(run) == n and all((x > lvl) if k == "close_above" else (x < lvl) for x in run):
                return b[0], f"close {b[4]:,.2f} on {b[0]}"
        elif k == "high_above" and b[2] >= lvl:
            return b[0], f"high {b[2]:,.2f} on {b[0]}"
        elif k == "low_below" and b[3] <= lvl:
            return b[0], f"low {b[3]:,.2f} on {b[0]}"
        last = b
    if not win:
        return None, ("window closed, not met" if bars and bars[-1][0] > until else
                      "not started" if bars and max(start, after) >= bars[-1][0] else "no prices yet")
    if bars and bars[-1][0] > until:
        return None, "window closed, not met"
    x = last or win[-1]
    return None, f"last close {x[4]:,.2f} ({x[0]})"


def play_outcome(p, met, bars_fn, cache, asof):
    """The play's state from its trigger date on: waiting, live, stopped, target, time stop."""
    whens = p.get("when") or []
    if not whens or not all(met.get(w) for w in whens):
        missing = [w for w in whens if not met.get(w)]
        return {"state": "waiting", "detail": "waits for: " + ", ".join(missing)}
    trig = max(met[w] for w in whens)
    under = p.get("underlying") or p.get("symbol")
    bars = [b for b in _bars_for(under, bars_fn, cache, asof) if b[0] > trig]
    if not bars:
        return {"state": "triggered", "trigger": trig, "detail": f"triggered on {trig}: entry at the next open"}
    entry = bars[0][1]
    long_ = p.get("direction", "up") == "up"
    stop, tgt, ts = p.get("stop"), p.get("target"), p.get("time_stop") or "9999"
    extra = [(x, {r[0]: r for r in _bars_for(x["sym"], bars_fn, cache, asof)}) for x in p.get("exit_if") or []]
    for b in bars:
        if stop is not None and ((b[4] < stop) if long_ else (b[4] > stop)):
            return _done("stopped", trig, entry, b, b[4], long_)
        for x, by_date in extra:
            o = by_date.get(b[0])
            if o and ((o[4] > x["level"]) if x["kind"] == "close_above" else (o[4] < x["level"])):
                r = _done("stopped", trig, entry, b, b[4], long_)
                r["detail"] += f"; {x['sym']} closed {o[4]:,.2f}"
                return r
        if tgt is not None and ((b[2] >= tgt) if long_ else (b[3] <= tgt)):
            return _done("target", trig, entry, b, tgt, long_)
        if b[0] >= ts:
            return _done("time stop", trig, entry, b, b[4], long_)
    last = bars[-1]
    mv = (last[4] / entry - 1) * 100 * (1 if long_ else -1)
    return {"state": "live", "trigger": trig, "entry": entry, "entry_date": bars[0][0], "last": last[4],
            "move_pct": mv, "detail": f"live since {bars[0][0]} at {entry:,.2f}; last {last[4]:,.2f} ({mv:+.1f}% in the play's direction)"}


def _done(state, trig, entry, b, px, long_):
    mv = (px / entry - 1) * 100 * (1 if long_ else -1)
    return {"state": state, "trigger": trig, "entry": entry, "exit": px, "exit_date": b[0], "move_pct": mv,
            "detail": f"{state} on {b[0]} at {px:,.2f} (entry {entry:,.2f}, {mv:+.1f}% in the play's direction)"}


def sizing(p, capital, price=None):
    """Plain sizing under the account's rules: shares up to the position cap; options via the translator."""
    from .rules import mandate
    pos = capital * mandate()["max_position_pct"] / 100
    if p.get("budget"):
        pos = min(pos, float(p["budget"]))
    inst = p.get("instrument", "shares")
    if inst == "shares":
        px = price or p.get("ref_price")
        return (f"up to ${pos:,.0f} ({mandate()['max_position_pct']:g}% of ${capital:,.0f})"
                + (f", about {pos / px:,.1f} shares at {px:,.2f}" if px else ""))
    exp = (f"expiry: {p['expiry']}" + (f" ({p['expiry_why']})" if p.get("expiry_why") else "") + "; ") if p.get("expiry") else ""
    what = (f"{p['spread']} {inst} spreads (buy the first strike, sell the second) up to ${pos:,.0f}; the translator's Pro "
            f"spread line prices them" if p.get("spread") else
            f"one {p['strike']} {inst} if its premium fits ${pos:,.0f}" if p.get("strike") else
            f"one {inst} if its premium fits ${pos:,.0f}")
    return (f"{what}; {exp}size it on the day (replace --entry with the trigger day's "
            f"close): gemini-tradingagents options "
            f"{p.get('options_symbol') or p.get('underlying')} --side {'long' if p.get('direction', 'up') == 'up' else 'short'} "
            f"--entry {p.get('entry_ref', '<price>')} --stop {p.get('stop_vehicle', p.get('stop'))} "
            f"--target {p.get('target_vehicle', p.get('target'))}" + (f" --hold {p['hold']}" if p.get("hold") else "") + " --dry")


def evaluate(s, out_dir, asof, bars_fn, capital=None):
    """One scenario's checklist, breaks and plays as of asof."""
    if s.get("error"):
        return {"id": s["id"], "name": s["name"], "error": s["error"]}
    from .rules import account
    capital = capital or account()["capital"]
    cache, met, rows = {}, {}, []
    for c in s.get("checks") or []:          # in file order: an `after` check must come after the one it waits for
        bars = _bars_for(c["sym"], bars_fn, cache, asof) if c.get("kind") != "map_at_least" else []
        d, det = check_one(c, bars, met, out_dir, asof)
        if d:
            met[c["id"]] = d
        rows.append({"id": c["id"], "label": c.get("label") or c["id"], "met": d, "detail": det, "leg": c.get("leg", "")})
    brk = []
    for c in s.get("breaks") or []:
        bars = _bars_for(c["sym"], bars_fn, cache, asof) if c.get("kind") != "map_at_least" else []
        d, det = check_one(c, bars, {}, out_dir, asof)
        brk.append({"label": c.get("label") or c.get("id", ""), "met": d, "detail": det})
    plays = []
    for p in s.get("plays") or []:
        o = play_outcome(p, met, bars_fn, cache, asof) if not any(b["met"] for b in brk) or p.get("ignore_breaks") else \
            {"state": "off", "detail": "scenario broken"}
        px = None
        if p.get("instrument", "shares") == "shares":
            px = (_bars_for(p.get("symbol"), bars_fn, cache, asof) or [[None] * 5])[-1][4]
        plays.append({**p, **{"outcome": o, "sizing": sizing(p, capital, px)}})
    taken = {}
    for p in sorted((p for p in plays if p.get("group") and p["outcome"].get("trigger")),
                    key=lambda p: p["outcome"]["trigger"]):         # stable: same day keeps file order
        g = p["group"]
        if g in taken:
            p["outcome"] = {"state": "skipped", "detail": f"the {g} leg was taken by {taken[g]}"}
        else:
            taken[g] = p.get("label", p.get("id"))
    for p in plays:
        if p.get("group") in taken and p["outcome"]["state"] == "waiting":
            p["outcome"] = {"state": "skipped", "detail": f"the {p['group']} leg was taken by {taken[p['group']]}"}
    names = {c["id"]: (c.get("label") or c["id"]) for c in s.get("checks") or []}
    plain = lambda t: t if not t.startswith("waits for: ") else "waits for: " + "; ".join(
        names.get(x.strip(), x.strip()) for x in t[len("waits for: "):].split(","))
    for row in rows:
        row["detail"] = plain(row["detail"])
    for p in plays:
        p["outcome"]["detail"] = plain(p["outcome"]["detail"])
    broken = [b for b in brk if b["met"]]
    status = ("broken" if broken else "expired" if s.get("until") and asof > s["until"] else
              "playing out" if met else "watching")
    return {"id": s["id"], "name": s.get("name", s["id"]), "from": s.get("from"), "until": s.get("until"),
            "summary": s.get("summary", ""), "checks": rows, "breaks": brk, "plays": plays, "status": status,
            "met": len(met), "total": len(rows)}


def evaluate_all(out_dir, asof, bars_fn, capital=None):
    out = []
    for s in load(out_dir):
        try:
            out.append(evaluate(s, out_dir, asof, bars_fn, capital))
        except Exception as e:
            out.append({"id": s.get("id"), "name": s.get("name", s.get("id")), "error": str(e)[:160]})
    return out


def text(results):
    """Lines for `watch`."""
    if not results:
        return []
    out = ["Scenarios (reports/scenarios; free):"]
    for r in results:
        if r.get("error"):
            out.append(f"  {r['name']}: {r['error']}")
            continue
        out.append(f"  {r['name']} ({r.get('from')} to {r.get('until')}): {r['status'].upper()} · {r['met']} of {r['total']} checks met")
        for c in r["checks"]:
            out.append(f"    [{'x' if c['met'] else ' '}] {c['label']}: {c['detail']}")
        for b in r["breaks"]:
            if b["met"]:
                out.append(f"    BROKEN: {b['label']}: {b['detail']}")
        for p in r["plays"]:
            out.append(f"    play {p.get('label', p.get('id'))}: {p['outcome']['state'].upper()} · {p['outcome']['detail']}")
    return out + [""]


def html(results, esc, fd=lambda x: x):
    """The brief's Scenarios section."""
    if not results:
        return ""
    parts = []
    for r in results:
        if r.get("error"):
            parts.append(f"<p class='warn'>{esc(r['name'])}: {esc(r['error'])}</p>")
            continue
        cls = {"broken": "down", "playing out": "up"}.get(r["status"], "")
        parts.append(f"<div class='card'><div class='kicker'>Scenario · {fd(r['from'])} to {fd(r['until'])}</div>"
                     f"<div class='big'>{esc(r['name'])} <span class='{cls}' style='font-size:14px'>{esc(r['status'])} · "
                     f"{r['met']} of {r['total']} checks met</span></div>"
                     + (f"<p>{esc(r['summary'])}</p>" if r.get("summary") else "") + "</div>")
        rows = "".join(f"<tr><td>{'✓' if c['met'] else '○'}</td><td>{esc(c.get('leg', ''))}</td><td>{esc(c['label'])}</td>"
                       f"<td class='note'>{esc(c['detail'])}</td></tr>" for c in r["checks"])
        rows += "".join(f"<tr><td class='{'down' if b['met'] else ''}'>{'✗' if b['met'] else '·'}</td><td>breaks it</td>"
                        f"<td>{esc(b['label'])}</td><td class='note'>{esc(b['detail'])}</td></tr>" for b in r["breaks"])
        parts.append(f"<div class='tw'><table><tr><th></th><th>Leg</th><th>Check</th><th>Now</th></tr>{rows}</table></div>")
        prow = "".join(
            f"<tr><td><b>{esc(p.get('label', p.get('id')))}</b><div class='note'>{esc(p.get('instrument', 'shares'))} · "
            f"{esc(p.get('symbol', ''))}</div></td><td>{esc(p.get('trigger_text', ', '.join(p.get('when') or [])))}</td>"
            f"<td>{esc(p.get('stop_text', ''))}</td><td>{esc(p.get('target_text', ''))}</td>"
            f"<td><b>{esc(p['outcome']['state'])}</b><div class='note'>{esc(p['outcome']['detail'])}</div></td>"
            f"<td class='note'>{esc(p['sizing'])}</td></tr>" for p in r["plays"])
        if prow:
            parts.append("<div class='tw'><table><tr><th>Play</th><th>Trigger</th><th>Stop (index close)</th><th>Target</th>"
                         f"<th>State</th><th>Size</th></tr>{prow}</table></div>")
    return "".join(parts) + ("<p class='note'>Checks and plays are recomputed from daily closes and maps each time; a play's "
                             "result is the underlying's move (option prices are not modelled). Observe mode: nothing is ordered.</p>")


def install_examples(out_dir, force=False):
    """Copy the bundled example scenarios into reports/scenarios (existing files are kept unless force)."""
    import shutil
    src = Path(__file__).parent / "scenarios"
    d = scen_dir(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    done = []
    for p in sorted(src.glob("*.json")):
        if force or not (d / p.name).exists():
            shutil.copyfile(p, d / p.name)
            done.append(p.name)
    return done


def cli(out_dir="reports", asof=None, init=False, force=False):
    from datetime import date
    from . import data
    lines = []
    if init:
        done = install_examples(out_dir, force)
        lines.append(f"Copied into {scen_dir(out_dir)}/: {', '.join(done)}" if done else
                     f"Nothing copied: the example scenarios are already in {scen_dir(out_dir)}/")
    res = evaluate_all(out_dir, asof or date.today().isoformat(), data.daily_bars)
    if not res:
        return "\n".join(lines + [f"No scenarios in {scen_dir(out_dir)}/ (gemini-tradingagents scenario --init copies the examples)."])
    return "\n".join(lines + text(res)).rstrip()
