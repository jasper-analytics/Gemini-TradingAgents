"""Playbook A as bought options: does the pit reversal's edge survive the bid/ask, time decay and volatility crush?

No free source has 10 years of option quotes, so each historical trade is priced with Black-Scholes:
- implied volatility = the VIX close on the signal (or exit-signal) day x the symbol's realized-vol ratio to SPY over
  the whole test (IWM's options are dearer than SPY's, DIA's a little cheaper); no skew;
- the contract the translator would pick: a call with delta about 0.6 on a $1 strike grid, on the first monthly
  (third-Friday) expiry at least max(30, 2 x the 20-session time stop in calendar days) days out;
- bought at mid + half the spread, sold at mid - half (GD_BT_SPREAD, 1.5% of the price, at least $0.02 a side);
- the same entries and exits as the shares test (exit at the next open after a close past the stop, at 2R or on
  day 20); the option's result is divided by the risk the translator would size on (worse of stop and sideways),
  so options and shares are both in R.

A second option column holds IV fixed at the entry level: the gap between the two is the volatility crush, the cost
of buying right after a VIX spike, which is exactly when this pattern fires. It is a model, not quotes: treat the
result as a direction and a size of effect, not as a backtest you can trade.
"""
import math
from datetime import date, timedelta

from . import data, templates
from .optrade import greeks, _env, _cal_days


def realized_vol(bars):
    rets = [math.log(b[4] / a[4]) for a, b in zip(bars, bars[1:]) if a[4] > 0 and b[4] > 0]
    if len(rets) < 20:
        return None
    mu = sum(rets) / len(rets)
    return math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1) * 252)


def monthly_on_or_after(d):
    """The first third-Friday expiry on or after d."""
    for m in range(0, 4):
        y, mo = d.year + (d.month - 1 + m) // 12, (d.month - 1 + m) % 12 + 1
        first = date(y, mo, 1)
        fri = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
        if fri >= d:
            return fri
    return d + timedelta(days=90)


def pick_strike(S, days, iv, target=0.6):
    """The $1-grid call strike whose delta is nearest the target."""
    best = None
    for k in range(int(S * 0.75), int(S * 1.1) + 1):
        g = greeks(S, float(k), days, iv, True)
        if g and (best is None or abs(g["delta"] - target) < abs(best[1]["delta"] - target)):
            best = (float(k), g)
    return best


def _quote(mid):
    half = max(_env("GD_BT_SPREAD", 0.015) / 2 * mid, 0.02)
    return mid + half, max(mid - half, 0.0)


def option_trade(t, iv_entry, iv_exit, hold_days):
    """One shares trade re-played as the call the translator would buy. Returns R for live IV and for fixed IV."""
    d0, d1 = date.fromisoformat(t["entry_date"]), date.fromisoformat(t["exit_date"])
    exp = monthly_on_or_after(d0 + timedelta(days=max(int(_env("GD_OPT_MIN_DTE", 30)), 2 * _cal_days(hold_days))))
    T0, T1 = (exp - d0).days, max((exp - d1).days, 1)
    S0, S1 = t["entry_px"], t["exit_px"]
    k, g0 = pick_strike(S0, T0, iv_entry, _env("GD_BT_DELTA", 0.6))
    ask, bid0 = _quote(g0["price"])
    move = S0 - t["stop"]
    days = _cal_days(hold_days)
    risk = max(g0["delta"] * move + (ask - bid0) + g0["theta_day"] * days / 2, (ask - bid0) + g0["theta_day"] * days) * 100
    out = {"strike": k, "expiry": exp.isoformat(), "dte": T0, "delta": round(g0["delta"], 3), "ask": round(ask, 2),
           "premium": round(ask * 100, 2), "risk": round(risk, 2), "iv_entry": iv_entry, "iv_exit": iv_exit}
    for name, iv1 in (("live", iv_exit), ("fixed", iv_entry)):
        g1 = greeks(S1, k, T1, iv1, True)
        _, bid1 = _quote(g1["price"])
        pnl = (bid1 - ask) * 100
        out[f"pnl_{name}"], out[f"r_{name}"] = round(pnl, 2), pnl / risk if risk > 0 else 0.0
    return out


def _pf(xs):
    gw, gl = sum(x for x in xs if x > 0), -sum(x for x in xs if x <= 0)
    return float("inf") if not gl and gw else (gw / gl if gl else None)


def _fmt_pf(p):
    return "n/a" if p is None else ("inf" if p == float("inf") else f"{p:.2f}")


def report(symbols, bars_fn=None, vix_fn=None, years=10):
    days = int(years * 252) + 60
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=days))
    vix = {d: c for d, _, _, _, c, _ in (vix_fn or (lambda: data.daily_bars(data.VIX, days=days)))()}
    hold = int(_env("GD_PIT_MAX_DAYS", 20))
    try:
        spy_rv = realized_vol(bars_fn("SPY"))
    except Exception:
        spy_rv = None
    budget, cap = 250.0, 2100.0
    lines = [f"PLAYBOOK A AS BOUGHT CALLS (Black-Scholes on the VIX, {years:g} years; first monthly >= "
             f"{max(int(_env('GD_OPT_MIN_DTE', 30)), 2 * _cal_days(hold))} days; delta target {_env('GD_BT_DELTA', 0.6):g}; spread {_env('GD_BT_SPREAD', 0.015):.1%} of the price; "
             "same entries and exits as the shares test; results in R of the risk each side would size on)",
             "A model, not quotes: read the direction and size of the effect, not the decimals."]
    pooled = []
    for s in symbols:
        try:
            b = bars_fn(s)
            bt = templates.backtest(b, vix)
        except Exception as e:
            lines.append(f"{s}: no test ({type(e).__name__}: {e})")
            continue
        rv = realized_vol(b)
        ratio = (rv / spy_rv) if (rv and spy_rv) else 1.0
        rows = []
        for t in bt["trades"]:
            v0, v1 = vix.get(t["signal_date"]), vix.get(t["exit_signal_date"])
            if not (v0 and v1):
                continue
            o = option_trade(t, v0 / 100 * ratio, v1 / 100 * ratio, hold)
            rows.append({**t, **o, "symbol": s})
        pooled += rows
        lines.append(_block(s, rows, ratio, budget, cap))
    lines.append(_block("POOLED", pooled, None, budget, cap))
    if pooled:
        worst = sorted(pooled, key=lambda r: r["r_live"])[:3]
        lines.append("Worst option trades: " + "; ".join(
            f"{r['symbol']} {r['entry_date']} ({r['exit']}, shares {r['r']:+.2f}R, call {r['r_live']:+.2f}R, "
            f"VIX {r['iv_entry'] * 100:.0f}->{r['iv_exit'] * 100:.0f} scaled)" for r in worst))
        lines.append("Reading: options keep the edge if their profit factor stays near the shares'; the gap between live "
                     "and fixed IV is what buying after a VIX spike costs; under 30 pooled trades, nothing here is proof.")
    return "\n".join(lines)


def _block(name, rows, ratio, budget, cap):
    if not rows:
        return f"{name}: no trades"
    n = len(rows)
    sh, lv, fx = [r["r"] for r in rows], [r["r_live"] for r in rows], [r["r_fixed"] for r in rows]
    crush = sum(r["iv_exit"] - r["iv_entry"] for r in rows) / n
    fit = sum(r["risk"] <= budget and r["premium"] <= cap for r in rows)
    fit500 = sum(r["risk"] <= 500 and r["premium"] <= cap for r in rows)
    risks = sorted(r["risk"] for r in rows)
    med = risks[n // 2]
    head = f"{name}" + (f" (IV = VIX x {ratio:.2f})" if ratio else "")
    return (f"{head}: {n} trades\n"
            f"    shares:            win {sum(x > 0 for x in sh) / n:.0%} · avg {sum(sh) / n:+.2f}R · profit factor {_fmt_pf(_pf(sh))}\n"
            f"    calls (IV moves):  win {sum(x > 0 for x in lv) / n:.0%} · avg {sum(lv) / n:+.2f}R · profit factor {_fmt_pf(_pf(lv))}\n"
            f"    calls (IV fixed):  win {sum(x > 0 for x in fx) / n:.0%} · avg {sum(fx) / n:+.2f}R · profit factor {_fmt_pf(_pf(fx))}\n"
            f"    avg IV change entry->exit {crush * 100:+.1f} points; avg premium ${sum(r['premium'] for r in rows) / n:,.0f}; "
            f"1 contract fits $250 risk and the $2,100 cap in {fit}/{n} (at that time's prices)\n"
            f"    risk per contract: median ${med:,.0f} (range ${risks[0]:,.0f}-${risks[-1]:,.0f}); fits at $500 risk in {fit500}/{n}\n"
            + _subset(rows, 500, cap))


def _subset(rows, budget, cap):
    """The trades one contract could actually take at this budget: does the edge hold on them?"""
    sub = [r for r in rows if r["risk"] <= budget and r["premium"] <= cap]
    if not sub:
        return f"    only the trades that fit ${budget:,.0f}: none"
    m = len(sub)
    sh, lv = [r["r"] for r in sub], [r["r_live"] for r in sub]
    return (f"    only the {m} trades that fit ${budget:,.0f}: shares avg {sum(sh) / m:+.2f}R, profit factor {_fmt_pf(_pf(sh))} · "
            f"calls win {sum(x > 0 for x in lv) / m:.0%}, avg {sum(lv) / m:+.2f}R, profit factor {_fmt_pf(_pf(lv))} · "
            f"avg call P/L ${sum(r['pnl_live'] for r in sub) / m:+,.0f} per contract")
