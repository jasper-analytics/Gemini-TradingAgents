"""Strategy R: the SMA20 reclaim, tested beyond the ticker it was written for.

The AAPL full run of 2026-12-05 produced "SMA20 Reclaim Continuation" (Sharpe 1.08, profit factor 2.95, 3/3 walk-forward
windows on AAPL). Its rules were written by a language model that may remember AAPL's history, so the honest test is to
run the SAME fixed rules, unchanged, on other tickers. Rules (indicators on the finished bar t-1, orders at bar t's open):
- entry if flat: close > SMA200, close > SMA20, and the bar before closed at or below its SMA20 (a fresh reclaim);
- exit at the next open after the first of: close < SMA20 - 1.0 x ATR14, close < SMA200, close >= entry + 2.5 x ATR at
  entry, or 30 sessions held.
Costs: 10 bps per side (as the desk's backtests). Compared with buy-and-hold over the same bars, which is the bar a
source must beat before it gets real money.
"""
import math

from . import data
from .templates import COST, _atr_series, _env, _pct, _stats


def _sma(closes, n):
    out, s = [], 0.0
    for i, c in enumerate(closes):
        s += c
        if i >= n:
            s -= closes[i - n]
        out.append(s / n if i >= n - 1 else float("nan"))
    return out


def signals(bars):
    """For each bar index i: True when bar i's close is a fresh reclaim (an entry at bar i+1's open)."""
    closes = [b[4] for b in bars]
    s20, s200 = _sma(closes, 20), _sma(closes, 200)
    out = [False] * len(bars)
    for i in range(1, len(bars)):
        if any(math.isnan(x) for x in (s20[i], s200[i], s20[i - 1])):
            continue
        out[i] = closes[i] > s200[i] and closes[i] > s20[i] and closes[i - 1] <= s20[i - 1]
    return out


def backtest(bars, windows=3):
    closes = [b[4] for b in bars]
    s20, s200, atr = _sma(closes, 20), _sma(closes, 200), _atr_series(bars)
    sig = signals(bars)
    max_days, tgt, stop_k = int(_env("GD_RECLAIM_MAX_DAYS", 30)), _env("GD_RECLAIM_TARGET_ATR", 2.5), _env("GD_RECLAIM_STOP_ATR", 1.0)
    equity, eq, pos, trades, invested = [1.0], 1.0, None, [], 0
    for t in range(1, len(bars)):
        o, c = bars[t][1], bars[t][4]
        if pos is not None:
            p = t - 1
            held = p - pos["i"] + 1
            hit = None
            if closes[p] < s20[p] - stop_k * atr[p]:
                hit = "stop"
            elif closes[p] < s200[p]:
                hit = "trend"
            elif closes[p] >= pos["raw"] + tgt * pos["atr"]:
                hit = "target"
            elif held >= max_days:
                hit = "time"
            if hit:
                px = o * (1 - COST)
                ret = px / pos["entry"] - 1
                eq = pos["base"] * (1 + ret)
                trades.append({"entry_date": bars[pos["i"]][0], "exit_date": bars[t][0], "exit": hit, "ret": ret,
                               "r": (px - pos["entry"]) / (stop_k * pos["atr"]) if pos["atr"] else 0.0, "held": held})
                pos = None
        if pos is None and sig[t - 1] and not math.isnan(atr[t - 1]):
            pos = {"i": t, "raw": o, "entry": o * (1 + COST), "atr": atr[t - 1], "base": eq}
        if pos is not None:
            eq = pos["base"] * (c * (1 - COST) / pos["entry"])
            invested += 1
        equity.append(eq)
    out = _stats(trades, equity, bars)
    out["time_invested"] = invested / max(1, len(bars) - 1)
    out["open"] = pos is not None
    last = max((i for i, s in enumerate(sig) if s), default=None)
    out["bars_since_signal"] = None if last is None else len(bars) - 1 - last
    n = len(bars)
    out["windows"] = []
    for w in range(windows):
        a, b = n * w // windows, n * (w + 1) // windows - 1
        out["windows"].append({"start": bars[a][0], "end": bars[b][0],
                               "trades": sum(bars[a][0] <= x["entry_date"] <= bars[b][0] for x in trades),
                               "return": equity[b] / equity[a] - 1 if equity[a] else 0.0})
    return out


def _pf(rets):
    gw, gl = sum(r for r in rets if r > 0), -sum(r for r in rets if r <= 0)
    return None if not rets else (float("inf") if not gl else gw / gl)


def _fpf(p):
    return "n/a" if p is None else ("inf" if p == float("inf") else f"{p:.2f}")


def report(symbols, bars_fn=None, years=10):
    days = int(years * 252) + 260                       # 200 bars of warm-up for the SMA200
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=days))
    etfs = {"SPY", "QQQ", "IWM", "DIA", "SMH", "XLE", "TLT", "GLD"}
    lines = [f"STRATEGY R: SMA20 RECLAIM (the AAPL rules of 2026-12-05, unchanged; {years:g} years of daily bars, 10 bps per "
             f"side; exit below SMA20 - {_env('GD_RECLAIM_STOP_ATR', 1):g} ATR or SMA200, +{_env('GD_RECLAIM_TARGET_ATR', 2.5):g} ATR "
             f"target, {_env('GD_RECLAIM_MAX_DAYS', 30):g}-session time stop)",
             "Ticker   trades/yr  win   avg/trade  PF     CAGR    Sharpe  max DD  invested | hold: CAGR  Sharpe | windows +"]
    groups, rows = {"index ETFs": [], "stocks": []}, []
    for s in symbols:
        try:
            b = bars_fn(s)
            r = backtest(b)
        except Exception as e:
            lines.append(f"{s}: no test ({type(e).__name__}: {e})")
            continue
        yrs = max(1e-9, len(b) / 252)
        rets = [t["ret"] for t in r["trades"]]
        wpos = sum(w["return"] > 0 for w in r["windows"])
        rows.append((s, r))
        groups["index ETFs" if s in etfs else "stocks"].append((s, r))
        lines.append(f"{s:8s} {r['n'] / yrs:6.1f}   {_pct(r['win_rate']):>6} {(sum(rets) / len(rets) if rets else 0) * 100:+7.2f}%  "
                     f"{_fpf(r['profit_factor']):>5}  {_pct(r['cagr']):>7} {r['sharpe']:6.2f} {_pct(r['max_drawdown']):>7} "
                     f"{_pct(r['time_invested']):>7} | {_pct(r['bh_cagr']):>7} {r['bh_sharpe']:5.2f} | {wpos}/{len(r['windows'])}"
                     + (f" · signal {r['bars_since_signal']} bar(s) ago" if r["bars_since_signal"] is not None
                        and r["bars_since_signal"] <= 3 else ""))
    for name, g in groups.items():
        if not g:
            continue
        rets = [t["ret"] for _, r in g for t in r["trades"]]
        n_all = sum(r["n"] for _, r in g)
        lines.append(f"POOLED {name} ({len(g)}): {n_all} trades · win {sum(x > 0 for x in rets) / max(1, len(rets)):.0%} · "
                     f"avg {sum(rets) / max(1, len(rets)) * 100:+.2f}% a trade · profit factor {_fpf(_pf(rets))} · "
                     f"3/3 windows on {sum(all(w['return'] > 0 for w in r['windows']) for _, r in g)}/{len(g)} · "
                     f"Sharpe above holding on {sum(r['sharpe'] > r['bh_sharpe'] for _, r in g)}/{len(g)} · "
                     f"drawdown smaller than holding's on {sum(r['max_drawdown'] > _hold_dd(r) for _, r in g)}/{len(g)}")
    lines.append("Reading: a real, general edge shows a profit factor above ~1.3 on most tickers and positive in most windows, "
                 "not just on AAPL. Beating holding on Sharpe is the bar for real money; a lower CAGR with a much smaller "
                 "drawdown can still be useful. Fixed rules, no fitting; past results are no promise. Not financial advice.")
    return "\n".join(lines)


def _hold_dd(r):
    return r.get("bh_max_drawdown", -1.0)
