"""Strategy templates from the GEX/VEX playbook, backtested in plain Python on free daily data (no model calls).

Playbook A, the pit reversal (a capitulation low into put-heavy positioning, bought after the VIX turns) needs no
historical maps: its daily-bar version uses only the stock's prices and the VIX, so it can be tested over 10 years
now. Rules (all computed on closed bars; orders fill at the next open):

  1. Flush: within the last 10 sessions the stock made its pit low at least GD_PIT_FLUSH_ATR (3) ATR14 below its
     20-session high.
  2. Failed continuation: after the flush, a session traded below the prior session's low but closed in the upper
     half of its own range.
  3. Snap: after that, at least one up close.
  4. VIX: the desk's own volatility state is "curl down" (a spike in the last 10 sessions and two closes under the
     5-day peak since).
  5. Entry: the first down close after the snap whose low holds above the pit low. Buy at the next open.
  Stop: a close below the pit low, or GD_MIN_STOP_ATR (0.5) ATR under entry if that is lower (exit at the next open). Target: a close at entry + GD_PIT_TARGET_R (2) x risk,
  risk = entry - pit low. Time stop: GD_PIT_MAX_DAYS (20) sessions. Costs: 10 bps per side.

The live map adds what this test cannot see (is the low really a -GEX pit, where is the next +GEX shelf); the test
answers the first question: does the price-and-VIX pattern have an edge on its own?
"""
import math
import os

from . import data

COST = 0.001   # per side: 5 bps commission + 5 bps slippage, as in the desk's Vibe backtests


def _env(k, d):
    try:
        return float(os.environ.get(k) or d)
    except ValueError:
        return float(d)


def _atr_series(bars, n=14):
    out, atr = [float("nan")], None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i][2], bars[i][3], bars[i - 1][4]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
        if len(trs) < n:
            out.append(float("nan"))
        elif len(trs) == n:
            atr = sum(trs) / n
            out.append(atr)
        else:
            atr = (atr * (n - 1) + tr) / n
            out.append(atr)
    return out


def pit_signals(bars, vix_by_date, max_entry_atr=None):
    """For each bar index: None, or the pit low that an entry at the next open would use. max_entry_atr (variant):
    skip a signal whose close is more than that many ATR above the pit low (the bounce already ran)."""
    flush_atr = _env("GD_PIT_FLUSH_ATR", 3)
    atr = _atr_series(bars)
    dates = [b[0] for b in bars]
    vix_dates = sorted(vix_by_date)
    vix_pos = {d: i for i, d in enumerate(vix_dates)}
    vix_closes = [vix_by_date[d] for d in vix_dates]
    sig = [None] * len(bars)
    for t in range(30, len(bars)):
        if dates[t] not in vix_pos:
            continue
        a = atr[t]
        if a != a or a <= 0:
            continue
        lo_i = min(range(t - 9, t + 1), key=lambda i: bars[i][3])
        pit = bars[lo_i][3]
        hi20 = max(b[2] for b in bars[max(0, lo_i - 20):lo_i + 1])
        if hi20 - pit < flush_atr * atr[lo_i if atr[lo_i] == atr[lo_i] else t]:
            continue
        # failed continuation after the pit day (or on it), then an up close, then today's first down close
        fail = next((j for j in range(lo_i, t) if bars[j][3] < bars[j - 1][3] and bars[j][4] >= (bars[j][2] + bars[j][3]) / 2), None)
        if fail is None:
            continue
        snap = next((j for j in range(fail + 1, t) if bars[j][4] > bars[j - 1][4]), None)
        if snap is None:
            continue
        if any(bars[j][4] < bars[j - 1][4] for j in range(snap + 1, t)):
            continue        # only the first pullback after the snap
        if not (bars[t][4] < bars[t - 1][4] and bars[t][3] > pit):
            continue
        if max_entry_atr and bars[t][4] - pit > max_entry_atr * a:
            continue
        k = vix_pos[dates[t]]
        st = data.vol_state(vix_closes[max(0, k - 40):k + 1])
        if st and st["state"] == "curl down":
            sig[t] = pit
    return sig


def backtest(bars, vix_by_date, windows=3, max_entry_atr=None):
    """Trades, metrics and walk-forward windows for the pit reversal on one symbol."""
    target_r, max_days = _env("GD_PIT_TARGET_R", 2), int(_env("GD_PIT_MAX_DAYS", 20))
    sig = pit_signals(bars, vix_by_date, max_entry_atr)
    atr = _atr_series(bars)
    min_stop = _env("GD_MIN_STOP_ATR", 0.5)     # the desk's own rule: a stop closer than this is noise
    trades, equity, pos = [], [1.0], None
    invested = 0
    for t in range(1, len(bars)):
        o, c = bars[t][1], bars[t][4]
        prev_eq = equity[-1]
        if pos is None and sig[t - 1] is not None:
            entry = o * (1 + COST)
            a = atr[t - 1] if atr[t - 1] == atr[t - 1] else 0.0
            stop = min(sig[t - 1], entry - min_stop * a)
            risk = entry - stop
            if risk > 0:
                pos = {"i": t, "entry": entry, "raw": o, "stop": stop, "risk": risk, "base": prev_eq}
        if pos is not None:
            invested += 1
            equity.append(pos["base"] * c / pos["entry"])
            held = t - pos["i"] + 1
            hit = (c < pos["stop"] and "stop") or (c >= pos["raw"] + target_r * pos["risk"] and "target") or (held >= max_days and "time")
            if hit and t + 1 < len(bars):
                px = bars[t + 1][1] * (1 - COST)
                ret = px / pos["entry"] - 1
                trades.append({"entry_date": bars[pos["i"]][0], "exit_date": bars[t + 1][0], "exit": hit, "ret": ret,
                               "r": (px - pos["entry"]) / pos["risk"], "signal_date": bars[pos["i"] - 1][0],
                               "entry_px": pos["raw"], "stop": pos["stop"], "exit_px": bars[t + 1][1],
                               "exit_signal_date": bars[t][0], "held": held})
                equity[-1] = pos["base"] * (1 + ret)
                pos = None
        else:
            equity.append(prev_eq)
    out = _stats(trades, equity, bars)
    out["time_invested"] = invested / max(1, len(bars) - 1)
    out["open"] = pos is not None
    out["signal_now"] = sig[-1] is not None
    n = len(bars)
    out["windows"] = []
    for w in range(windows):
        a, b = n * w // windows, n * (w + 1) // windows - 1
        tw = [x for x in trades if bars[a][0] <= x["entry_date"] <= bars[b][0]]
        out["windows"].append({"start": bars[a][0], "end": bars[b][0], "trades": len(tw),
                               "return": equity[b] / equity[a] - 1 if equity[a] else 0.0})
    return out


def _stats(trades, equity, bars):
    rets = [b / a - 1 for a, b in zip(equity, equity[1:]) if a]
    mu = sum(rets) / len(rets) if rets else 0
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)) if len(rets) > 1 else 0
    peak, mdd = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    years = max(1e-9, len(bars) / 252)
    wins = [t for t in trades if t["ret"] > 0]
    gw, gl = sum(t["ret"] for t in wins), -sum(t["ret"] for t in trades if t["ret"] <= 0)
    closes = [b[4] for b in bars]
    bh = [b / a - 1 for a, b in zip(closes, closes[1:])]
    bmu = sum(bh) / len(bh) if bh else 0
    bsd = math.sqrt(sum((r - bmu) ** 2 for r in bh) / (len(bh) - 1)) if len(bh) > 1 else 0
    return {"trades": trades, "n": len(trades), "win_rate": len(wins) / len(trades) if trades else None,
            "avg_r": sum(t["r"] for t in trades) / len(trades) if trades else None,
            "profit_factor": gw / gl if gl else (float("inf") if gw else None),
            "total_return": equity[-1] - 1, "cagr": equity[-1] ** (1 / years) - 1 if equity[-1] > 0 else -1.0,
            "sharpe": mu / sd * math.sqrt(252) if sd else 0.0, "max_drawdown": mdd,
            "bh_cagr": (closes[-1] / closes[0]) ** (1 / years) - 1, "bh_sharpe": bmu / bsd * math.sqrt(252) if bsd else 0.0,
            "bh_max_drawdown": _max_dd(closes)}


def _max_dd(xs):
    peak, mdd = (xs[0] if xs else 0), 0.0
    for x in xs:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1 if peak else 0.0)
    return mdd


def live_signals(symbols, bars_fn, vix_by_date, now_utc):
    """Pit-reversal signals on the last finished bar, as shadow-trade dicts (entry = last close for reference; the
    forward test fills at the next open). Errors skip a symbol."""
    target_r, max_days = _env("GD_PIT_TARGET_R", 2), int(_env("GD_PIT_MAX_DAYS", 20))
    min_stop = _env("GD_MIN_STOP_ATR", 0.5)
    out = []
    for s in symbols:
        try:
            bars = bars_fn(s)
            sig = pit_signals(bars, vix_by_date, _env("GD_PIT_MAX_ENTRY_ATR", 0) or None)
        except Exception:
            continue
        if not bars or sig[-1] is None:
            continue
        c, a = bars[-1][4], _atr_series(bars)[-1]
        stop = min(sig[-1], c - min_stop * a)
        out.append({"time_utc": f"{bars[-1][0]} 21:00 UTC", "symbol": s, "source": "template A pit reversal", "side": "long",
                    "entry": round(c, 4), "stop": round(stop, 4), "target": round(c + target_r * (c - stop), 4),
                    "horizon": max_days, "note": f"pit low {sig[-1]:g}, VIX curl down; generated {now_utc}"})
    return out


def _pct(x):
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def report(symbols, bars_fn=None, vix_fn=None, years=10):
    """Text report: one block per symbol and a pooled line (the pattern is rare, so the pooled sample matters most)."""
    days = int(years * 252) + 60
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=days))
    vix = {d: c for d, _, _, _, c, _ in (vix_fn or (lambda: data.daily_bars(data.VIX, days=days)))()}
    lines = [f"PLAYBOOK A: PIT REVERSAL (price + VIX only, {years:g} years of daily bars, 10 bps per side, "
             f"target {_env('GD_PIT_TARGET_R', 2):g}R, time stop {_env('GD_PIT_MAX_DAYS', 20):g} sessions)"]
    var_k = _env("GD_PIT_VARIANT_ENTRY_ATR", 2)
    lines.append(f"VARIANT (decided before testing): skip a signal whose close is more than {var_k:g} ATR above the pit low")
    pooled, pooled_v = [], []
    for s in symbols:
        try:
            b_ = bars_fn(s)
            r = backtest(b_, vix)
            rv = backtest(b_, vix, max_entry_atr=var_k) if var_k else None
        except Exception as e:      # one bad ticker never stops the rest
            lines.append(f"{s}: no test ({type(e).__name__}: {e})")
            continue
        pooled += r["trades"]
        pf = r["profit_factor"]
        avg = "n/a" if r["avg_r"] is None else format(r["avg_r"], "+.2f")
        pfs = "n/a" if pf is None else ("inf" if pf == float("inf") else format(pf, ".2f"))
        lines.append(f"{s}: trades {r['n']} · win rate {_pct(r['win_rate'])} · avg {avg}R · "
                     f"profit factor {pfs} · CAGR {_pct(r['cagr'])} · "
                     f"Sharpe {r['sharpe']:.2f} · max drawdown {_pct(r['max_drawdown'])} · invested {_pct(r['time_invested'])}")
        lines.append(f"    buy-and-hold: CAGR {_pct(r['bh_cagr'])} · Sharpe {r['bh_sharpe']:.2f}")
        lines.append("    walk-forward: " + " · ".join(f"{w['start'][:7]} to {w['end'][:7]} {_pct(w['return'])} ({w['trades']} trades)"
                                                       for w in r["windows"]))
        if rv is not None:
            pooled_v += rv["trades"]
            pv = rv["profit_factor"]
            lines.append(f"    variant: trades {rv['n']} · profit factor "
                         f"{'n/a' if pv is None else ('inf' if pv == float('inf') else format(pv, '.2f'))} · CAGR {_pct(rv['cagr'])} · windows "
                         + " / ".join(_pct(w["return"]) for w in rv["windows"]))
        if r["signal_now"] or r["open"]:
            lines.append(f"    NOW: {'entry signal on the last bar (buy at the next open)' if r['signal_now'] else 'a trade is open'}")
    for name, pl in (("POOLED", pooled), ("POOLED VARIANT", pooled_v if var_k else None)):
        if pl is None:
            continue
        if not pl:
            lines.append(f"{name}: no trades")
            continue
        w = [t for t in pl if t["ret"] > 0]
        by = {}
        for t in pl:
            by[t["exit"]] = by.get(t["exit"], 0) + 1
        gw, gl = sum(t["ret"] for t in w), -sum(t["ret"] for t in pl if t["ret"] <= 0)
        lines.append(f"{name}: {len(pl)} trades · win rate {len(w) / len(pl) * 100:.0f}% · avg "
                     f"{sum(t['r'] for t in pl) / len(pl):+.2f}R · avg return per trade "
                     f"{sum(t['ret'] for t in pl) / len(pl) * 100:+.2f}% · profit factor "
                     f"{'inf' if not gl else format(gw / gl, '.2f')} · exits " + ", ".join(f"{k} {v}" for k, v in sorted(by.items())))
        if len(pl) < 30:
            lines.append(f"{name}: under 30 trades in total: not enough to judge; add tickers.")
    return "\n".join(lines)
