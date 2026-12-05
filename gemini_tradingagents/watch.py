"""Free daily check between full runs. No model calls.

After each real run, save_state() keeps what the next check needs in reports/watch/: the backtested strategies' code
(copied from Vibe's run folder), their signal on the last bar, the judge's `revisit_if` conditions and your GEX levels.
`gemini-tradingagents watch` then reruns each strategy's own code on the latest daily prices (in Vibe-Trading's venv,
which has pandas), checks the conditions against the latest close, and says which tickers deserve a full run today."""
import json
import os
import shutil
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

from . import data

RUNNER = r"""
import importlib.util, json, sys
import pandas as pd
path, code = sys.argv[1], sys.argv[2]
bars = json.load(sys.stdin)
df = pd.DataFrame([b[1:6] for b in bars], columns=["open", "high", "low", "close", "volume"],
                  index=pd.DatetimeIndex([b[0] for b in bars]))
spec = importlib.util.spec_from_file_location("signal_engine", path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
sig = mod.SignalEngine().generate({code: df})[code].reindex(df.index).fillna(0.0)
print(json.dumps([[d.strftime("%Y-%m-%d"), float(v)] for d, v in sig.items()]))
"""


def state_dir(out_dir):
    return Path(out_dir) / "watch"


def _levels(gmap):
    """GEX strikes from the checked map: the largest positive/negative strike above and below spot, for all expiries
    and for expiries within 6 weeks."""
    if not gmap or not gmap.get("use"):
        return None
    lv = {}
    for name, c in (("all expiries", (gmap.get("computed") or {}).get("GEX")),
                    ("within 6 weeks", ((gmap.get("buckets") or {}).get("horizon") or {}).get("GEX"))):
        if c:
            got = {k: float(c[k][0]) for k in ("pos_above", "pos_below", "neg_above", "neg_below") if c.get(k)}
            if got:
                lv[name] = got
    return {"as_of": gmap.get("as_of"), "levels": lv} if lv else None


def read_levels(r):
    """The levels the playbook triggers need, from the run's map features (None without a used map)."""
    gm = r.get("options_map") or {}
    f = gm.get("features") if gm.get("use") else None
    if not f:
        return None
    spot = f["spot"]
    below = (f["configuration"].get("below") or {})
    return {"atr": f["atr"], "floor": f.get("floor"),
            "pit": below.get("strike") if below.get("sign") == "-" else None,
            "polarity_up": [p["between"][1] for p in f.get("polarity_levels", [])
                            if p["below_sign"] == "-" and p["above_sign"] == "+" and p["between"][1] > spot],
            "vex_below": ((f.get("vex") or {}).get("middle") or {}).get("below")}


def save_state(r, out_dir):
    """Keep what `watch` needs after a real run. Strategy code is copied, so Vibe can clean its own folders."""
    sym = r["symbol"]
    d = state_dir(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    vibe = next((s for s in r.get("stages") or [] if s.get("stage") == "Vibe-Trading"), {})
    strategies = []
    for b in vibe.get("backtests") or []:
        src = Path(b.get("path") or "") / "code" / "signal_engine.py"
        code_file = None
        if src.is_file():
            code_file = d / f"{sym}-s{b['index']}.py"
            shutil.copyfile(src, code_file)
        strategies.append({k: b.get(k) for k in ("index", "name", "signal_now", "signal_since", "sharpe", "trades",
                                                 "profit_factor", "wf_profitable", "wf_windows", "wf_last_return")}
                          | {"code_file": code_file.name if code_file else None})
    m = r.get("metrics") or {}
    st = {"symbol": sym, "generated": r.get("generated"), "final": r.get("final"), "last_close": m.get("last_close"),
          "last_bar": m.get("date"), "atr14": m.get("atr14"), "strategies": strategies,
          "revisit_if": (r.get("judge") or {}).get("revisit_if") or [], "gex": _levels(r.get("options_map")),
          "earnings": {k: ((r.get("vol") or {}).get("earnings") or {}).get(k) for k in ("next", "last")},
          "read": read_levels(r)}
    (d / f"{sym}.json").write_text(json.dumps(st, indent=1), encoding="utf-8")
    return d / f"{sym}.json"


def finished_bars(sym, bars, now=None):
    """Drop today's bar while its session is still open, so a signal never fires on half a day. US stocks: the bar
    dated today (New York) before 16:15 ET. Crypto (24/7, UTC days): the bar dated today UTC."""
    from zoneinfo import ZoneInfo
    now = now or datetime.now(timezone.utc)
    if not bars:
        return bars, False
    if data.is_crypto(sym):
        today, open_ = now.date().isoformat(), True
    else:
        ny = now.astimezone(ZoneInfo("America/New_York"))
        today, open_ = ny.date().isoformat(), (ny.hour, ny.minute) < (16, 15)
    if bars[-1][0] == today and open_:
        return bars[:-1], True
    return bars, False


def _vibe_python():
    from .stages import vibe_exe
    exe = Path(vibe_exe())
    for name in ("python", "python3"):
        if (exe.parent / name).exists():
            return str(exe.parent / name)
    return None


def run_strategy(code_file, sym, bars, py=None):
    """[(date, signal)] from the strategy's own SignalEngine on these bars, or raises with the reason."""
    from .stages import vibe_codes
    py = py or _vibe_python()
    if not py:
        raise RuntimeError("Vibe-Trading's Python not found (run install.sh)")
    p = subprocess.run([py, "-I", "-c", RUNNER, str(code_file), vibe_codes(sym)[0]], input=json.dumps(bars),
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip().splitlines()[-1][:200] if (p.stderr or p.stdout).strip() else f"exit {p.returncode}")
    return json.loads(p.stdout.strip().splitlines()[-1])


def side_run(sig):
    """(side, since, bars) of the current run of the same side at the end of a [(date, value)] list."""
    sign = lambda v: "long" if v > 1e-9 else "short" if v < -1e-9 else "flat"
    if not sig:
        return None, None, 0
    side, n, since = sign(sig[-1][1]), 0, sig[-1][0]
    for d_, v in reversed(sig):
        if sign(v) != side:
            break
        n, since = n + 1, d_
    return side, since, n


def calendar_lines(st, bars, vix_closes=None):
    """VIX state and the earnings/expiry flags for today, from the saved earnings dates (no lookup)."""
    e = dict(st.get("earnings") or {})
    e["source"] = "saved at the last full run"
    v = data.vol_context(bars, vix_closes, e)
    x, s_ = v.get("vix"), v.get("stock")
    head = "  volatility: " + (f"VIX {x['vix']:.2f} {x['state']}" if x else "VIX n/a") + (f" · stock vol {s_['trend']}" if s_ else "")
    return [head] + [f"  flag: {f}" for f in v["flags"]], v


def check(st, bars, run=run_strategy, today=None, now=None, vix_closes=None):
    """One ticker: (lines, triggers). Triggers are the reasons a full run is worth paying for today."""
    today = today or date.today()
    bars, dropped = finished_bars(st["symbol"], bars, now)
    m = data.metrics(bars)
    last, atr, last_bar = m.get("last_close"), m.get("atr14"), m.get("date")
    sym = st["symbol"]
    lines, trig = [], []
    gen = st.get("generated") or ""
    try:
        age = (today - date.fromisoformat(gen[:10])).days
    except ValueError:
        age = None
    lines.append(f"{sym}: close {last:,.2f} on {last_bar} · last full run {gen[:10] or '?'} ({st.get('final')}"
                 + (f", {age} days ago)" if age is not None else ")"))
    if dropped:
        lines.append("  (today's session is still open: its unfinished bar is ignored; run watch after the US close)")
    cal, volctx = calendar_lines(st, bars, vix_closes)
    lines += cal
    due = int(os.environ.get("GD_WATCH_FULL_RUN_DAYS", "7"))
    if age is not None and age >= due:
        trig.append(f"last full run is {age} days old (GD_WATCH_FULL_RUN_DAYS {due})")
    since_run = [b for b in bars if b[0] > (st.get("last_bar") or "")]
    hi = max((b[2] for b in since_run), default=None)
    lo = min((b[3] for b in since_run), default=None)
    closes = [b[4] for b in since_run]
    atr_d = lambda lvl: f"{abs(last - lvl) / atr:.1f} ATR" if atr else "?"
    live_now, live_bars = {}, {}
    for s in st.get("strategies") or []:
        sh = s.get("sharpe")
        tag = f"  strategy {s['index']}: {s['name']} (Sharpe {'n/a' if sh is None else format(sh, '.2f')}"
        lr = s.get("wf_last_return")
        tag += f"; LOST {lr * 100:+.1f}% in its latest window: Python blocks trades on it)" if lr is not None and lr < 0 else ")"
        cf = s.get("code_file")
        if not cf:
            lines.append(tag + ": no saved code, cannot recheck")
            continue
        try:
            side, since, n = side_run(run(Path(st["_dir"]) / cf, sym, bars))
        except Exception as e:
            lines.append(tag + f": recheck failed ({str(e)[:120]})")
            continue
        live_now[s["index"]] = side
        live_bars[s["index"]] = n
        was = s.get("signal_now")
        if side in ("long", "short") and side != was:
            lines.append(tag + f": NEW {side.upper()} since {since} (was {was})")
            trig.append(f"strategy {s['index']} turned {side} on {since}")
        elif side in ("long", "short"):
            lines.append(tag + f": still {side.upper()} since {since} ({n} bars)")
        else:
            lines.append(tag + f": flat" + (f" (was {was}, turned flat {since})" if was in ("long", "short") else ""))
    for c in st.get("revisit_if") or []:
        k, lvl, note = c.get("kind"), c.get("level"), c.get("note", "")
        if k == "signal":
            from .rules import mandate
            age_max = int(mandate()["max_signal_age"])
            live = live_now.get(c.get("strategy")) in ("long", "short")
            n_on = live_bars.get(c.get("strategy")) or 0
            on = live and n_on <= age_max          # the desk only trades a fresh signal (rules.signal_age)
            state = ("YES" if on else f"not yet (on for {n_on} bars: a full run needs a fresh signal, at most {age_max} bars old)"
                     if live else "not yet")
            lines.append(f"  revisit if strategy {c.get('strategy')} turns on: {state} · {note}")
            if on:
                trig.append(f"judge's condition met: strategy {c.get('strategy')} turned on {n_on} bar(s) ago")
        elif k in ("close_above", "close_below") and lvl is not None:
            hit = [x for x in closes if (x > lvl if k == "close_above" else x < lvl)]
            word = "above" if k == "close_above" else "below"
            lines.append(f"  revisit if a close {word} {lvl:,.2f}: " + (f"YES ({len(hit)} close(s) since the run)" if hit
                         else f"not yet, {atr_d(lvl)} away") + f" · {note}")
            if hit:
                trig.append(f"judge's condition met: close {word} {lvl:,.2f}")
        else:
            lines.append(f"  reminder (not checkable): {note}")
    rd = st.get("read")
    vs = ((volctx or {}).get("vix") or {}).get("state")
    if rd:
        a = rd.get("atr") or atr or 0
        fl, pit = rd.get("floor"), rd.get("pit")
        recent = since_run[-3:]                 # a trigger is fresh for 3 bars, like a strategy signal (max_signal_age)
        last = closes[-1] if closes else None
        if fl is not None and last is not None and last < fl:
            lines.append(f"  floor {fl:g} broken: the last close {last:,.2f} is below it; the map's support is gone "
                         "(take fresh maps before acting)")
        elif (fl is not None and vs not in ("rising", "spike")
              and any(b[3] <= fl + 0.25 * a and b[4] > fl for b in recent)):
            lines.append(f"  PLAYBOOK B: a low tapped the floor {fl:g} and closed above it in the last {len(recent)} bar(s), vol {vs}")
            trig.append(f"playbook B shelf tap at {fl:g}")
            stop = fl - 0.25 * a
            if last is not None and last > stop:
                lines.append(f"    options idea (observe): gemini-tradingagents options {sym} --side long --entry {last:.2f} "
                             f"--stop {stop:.2f} --source \"playbook B\"")
        lo_recent = min((b[3] for b in recent), default=None)
        if pit is not None and vs == "curl down" and lo_recent is not None and lo_recent <= pit + 0.25 * a:
            lines.append(f"  PLAYBOOK A: price reached the -GEX pit {pit:g} and the VIX is curling down")
            trig.append(f"playbook A pit reversal setup at {pit:g}")
        for lvl in rd.get("polarity_up") or []:
            if len(closes) >= 3 and closes[-1] > lvl and closes[-2] > lvl and min(closes[:-2]) <= lvl:
                lines.append(f"  PLAYBOOK C: two closes above polarity level {lvl:g} (into +GEX); buy the re-test, not the break")
                trig.append(f"playbook C acceptance above {lvl:g}")
        if rd.get("vex_below") == "+" and vs in ("rising", "spike") and "long" in live_now.values():
            lines.append("  WARNING rug risk: a strategy is long, +VEX sits below spot and the VIX is " + vs)
            trig.append("rug risk for a live long (VIX " + vs + ")")
    g = st.get("gex")
    if g:
        crossed = []
        for name, lv in g["levels"].items():
            for k in ("pos_above", "neg_above"):
                strike = lv.get(k)
                if strike and hi is not None and hi >= strike:
                    crossed.append(f"{name} {k.replace('_', ' ')} {strike:g} reached (high {hi:,.2f})")
            for k in ("pos_below", "neg_below"):
                strike = lv.get(k)
                if strike and lo is not None and lo <= strike:
                    crossed.append(f"{name} {k.replace('_', ' ')} {strike:g} reached (low {lo:,.2f})")
        lines.append(f"  GEX levels (maps as of {g.get('as_of')}): " + ("; ".join(crossed) if crossed else "none reached since the run"))
        # suggest a full run only when the last 3 bars reached a level, not every day after an old touch
        if crossed and since_run:
            bl, bh = min(b[3] for b in since_run[-3:]), max(b[2] for b in since_run[-3:])
            fresh = [s_ for lv in g["levels"].values() for k, s_ in lv.items() if s_ and
                     ((k in ("pos_above", "neg_above") and bh >= s_) or (k in ("pos_below", "neg_below") and bl <= s_))]
            if fresh:
                trig.append("price reached a GEX level from your map in the last 3 sessions (take fresh maps)")
    lines.append("  -> full run: " + ("SUGGESTED (" + "; ".join(trig) + ")" if trig else "not needed today"))
    if trig and not since_run and not any(t.startswith("last full run is") for t in trig):
        # nothing has traded since the last full run: it already saw these prices and this VIX, so a second run adds
        # nothing; the warnings above still stand
        lines[-1] = f"  -> full run: not needed yet (no new session since the last run; would be: {'; '.join(trig)})"
        trig = []
    return lines, trig


def template_section(out_dir, bars_fn, vix_fn=None):
    """Forward test of the pit-reversal template on GD_TEMPLATE_SYMBOLS (default SPY,QQQ,IWM,DIA; empty turns it
    off): live signals go to shadow.csv, and `score` settles them with the template's own rules."""
    from . import laws, templates
    syms = [x.strip().upper() for x in os.environ.get("GD_TEMPLATE_SYMBOLS", "SPY,QQQ,IWM,DIA").split(",") if x.strip()]
    if not syms:
        return []
    try:
        vix = {b[0]: b[4] for b in finished_bars(data.VIX, [list(b) for b in (vix_fn or data.vix_bars)()])[0]}
        sigs = templates.live_signals(syms, lambda s: finished_bars(s, [list(b) for b in bars_fn(s)])[0], vix,
                                      datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    except Exception as e:
        return [f"Template A (pit reversal) forward test: not checked ({str(e)[:120]})"]
    if not sigs:
        return [f"Template A (pit reversal) forward test on {', '.join(syms)}: no signal today"]
    laws.template_shadows(Path(out_dir) / "shadow.csv", sigs, {"vix": {"state": "curl down", "vix": vix[max(vix)] if vix else None}})
    return [f"Template A (pit reversal) forward test: signal on {', '.join(s['symbol'] for s in sigs)} "
            "(recorded in shadow.csv as shadow trades, not orders: entry at the next open, stop on a close below "
            + "; ".join(f"{s['symbol']} {s['stop']:g}" for s in sigs) + ", 2R target, 20 sessions)"]


def index_section(out_dir, bars_fn, today=None):
    """Free daily check of the index maps (GD_MARKET_SYMBOLS, default SPX,QQQ) between map days: where the last close
    sits against the latest logged map's floor, King and ceiling, and whether it has crossed one since the map."""
    from . import market
    today = today or datetime.now(timezone.utc).date().isoformat()
    lines = []
    for sym in market._syms():
        log = market.latest(out_dir, sym, today)
        x = market.summarize(log) if log else None
        if not x:
            lines.append(f"  {sym}: no index map in the last {float(os.environ.get('GD_MARKET_MAX_DAYS') or 7):g} days")
            continue
        try:
            bars = finished_bars(sym, [list(b) for b in bars_fn(sym)])[0]
        except Exception as e:
            lines.append(f"  {sym}: prices not loaded ({str(e)[:100]})")
            continue
        if not bars:
            continue
        c, day = bars[-1][4], bars[-1][0]
        atr = (log.get("features") or {}).get("atr") or 1
        d = lambda k: f"{(k - c) / atr:+.1f} ATR"
        parts = [f"floor {x['floor']:g} ({d(x['floor'])}{', fades this week' if x['floor_fades'] else ''})" if x["floor"] else "no floor",
                 f"King {x['king']:g} ({d(x['king'])}, {x['king_sign']}GEX)",
                 f"ceiling {x['ceiling']:g} ({d(x['ceiling'])})" if x["ceiling"] else "no ceiling"]
        lines.append(f"  {sym}: close {c:,.2f} on {day} · {x['regime']} on the {x['session']} map · " + " · ".join(parts))
        alerts = []
        if x["floor"] and c < x["floor"]:
            alerts.append(f"closed BELOW the floor {x['floor']:g}: the map's support is gone (take fresh maps)")
        if x["ceiling"] and c > x["ceiling"]:
            alerts.append(f"closed ABOVE the ceiling {x['ceiling']:g}: the map's cap is cleared (take fresh maps)")
        if (x["spot"] - x["king"]) * (c - x["king"]) < 0:
            alerts.append(f"crossed the King {x['king']:g} since the map (now {'above' if c > x['king'] else 'below'} it)")
        lines += [f"    ! {a}" for a in alerts]
    from . import branch
    vsym = branch.vix_symbol()
    vlog = market.latest(out_dir, vsym, today) if vsym else None
    v = market.vix_read(vlog) if vlog and vlog.get("use") else None
    if v:
        try:
            vb = finished_bars(vsym, [list(b) for b in bars_fn(vsym)])[0]
        except Exception:
            vb = []
        if vb:
            c = vb[-1][4]
            near_up = [k for k in v["acc_above"] + ([v["brake"]] if v["brake"] else []) if k > c]
            g = lambda k: "none" if k is None else f"{k:g}"
            lines.append(f"  {vsym}: close {c:.2f} on {vb[-1][0]} · pivot {v['pivot']:g} ({'-' if v['pivot_k'] < 0 else '+'}GEX) · "
                         f"settle {g(v['settle'])} · next above {g(min(near_up) if near_up else None)} (map of {v['session']})")
            b = branch.state(out_dir, today, bars_fn)
            if b:
                lines += branch.text(b)
                try:
                    branch.record(out_dir, b)
                except OSError:
                    pass
    return (["Index levels (latest index maps; free):"] + lines + [""]) if lines else []


def scenario_section(out_dir, bars_fn, today=None):
    """The checklists of the scenarios in reports/scenarios (free)."""
    from . import scenario
    try:
        return scenario.text(scenario.evaluate_all(out_dir, today or datetime.now(timezone.utc).date().isoformat(), bars_fn))
    except Exception as e:
        return [f"Scenarios: not checked ({str(e)[:120]})", ""]


def watch(out_dir="reports", symbols=None, bars_fn=None, vix_fn=None):
    d = state_dir(out_dir)
    tmpl = (index_section(out_dir, bars_fn or data.daily_bars) + scenario_section(out_dir, bars_fn or data.daily_bars)
            + template_section(out_dir, bars_fn or data.daily_bars, vix_fn))
    files = sorted(d.glob("*.json")) if d.is_dir() else []
    if symbols:
        files = [f for f in files if f.stem in {s.upper() for s in symbols}]
    if not files:
        return ("Nothing to watch yet. Every full run from now on saves its strategies and the judge's conditions in "
                f"{d}/; `watch` checks them for free." + ("\n" + "\n".join(tmpl) if tmpl else ""))
    bars_fn = bars_fn or data.daily_bars
    try:
        vix_closes = [b[4] for b in finished_bars(data.VIX, [list(b) for b in (vix_fn or data.vix_bars)()])[0]]
    except Exception:
        vix_closes = None
    out, todo = [], []
    for f in files:
        st = json.loads(f.read_text(encoding="utf-8"))
        st["_dir"] = str(d)
        try:
            bars = [list(b) for b in bars_fn(st["symbol"])]
        except Exception as e:
            out.append(f"{st['symbol']}: prices not loaded ({str(e)[:120]})")
            continue
        lines, trig = check(st, bars, vix_closes=vix_closes)
        out += lines + [""]
        if trig:
            todo.append(st["symbol"])
    head = f"Watch · {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC · no model calls\n" + (
        f"Full run suggested: {', '.join(todo)}\n" if todo else "No full run needed today.\n")
    return head + "\n" + "\n".join(out + tmpl).rstrip()
