"""Risk overlay test: does stepping aside on simple volatility or trend signals help a core index holding?

Three rules, fixed before testing (no tuning), each compared with buy-and-hold on the same symbol:
- VIX state: out while the VIX state (data.vol_state, the one the desk uses) is "spike" or "rising"; in otherwise;
- VIX level: out when the VIX closes above 25, back in when it closes below 20 (the gap stops whipsaws);
- 200-day trend: out when the symbol closes below its 200-day average, in when above (a classic benchmark that
  uses no VIX, to show whether the VIX adds anything).
A signal at one day's close sets the position for the next day's close-to-close return; every switch costs
GD_BT_SWITCH_COST (0.10%); cash earns GD_BT_CASH_RATE (0% a year: conservative; T-bills paid ~0-5% over the decade).
Results for the whole test and for each half, so a rule that only worked once shows up.
"""
import math

from . import data
from .optrade import _env


def _sma(xs, n, i):
    return sum(xs[i - n + 1:i + 1]) / n if i >= n - 1 else None


def positions(bars, vix):
    """{rule: [0/1 position held over day i -> i+1]} for each bar index i."""
    closes = [b[4] for b in bars]
    vix_by = vix
    vix_hist, out = [], {"VIX state": [], "VIX level": [], "200-day trend": []}
    lvl_in, hi, lo = 1, _env("GD_OVERLAY_VIX_OUT", 25), _env("GD_OVERLAY_VIX_IN", 20)
    for i, b in enumerate(bars):
        v = vix_by.get(b[0])
        if v:
            vix_hist.append(v)
        st = data.vol_state(vix_hist[-30:]) if len(vix_hist) >= 21 else None
        out["VIX state"].append(0 if st and st["state"] in ("spike", "rising") else 1)
        if v:
            lvl_in = 0 if v > hi else (1 if v < lo else lvl_in)
        out["VIX level"].append(lvl_in)
        sma = _sma(closes, 200, i)
        out["200-day trend"].append(1 if sma is None or closes[i] >= sma else 0)
    return out


def equity(bars, pos):
    """Daily equity of holding the symbol when pos[i-1] == 1 and cash otherwise; switches pay the cost."""
    cost, cash_d = _env("GD_BT_SWITCH_COST", 0.001), _env("GD_BT_CASH_RATE", 0.0) / 252
    eq, curve, switches = 1.0, [1.0], 0
    for i in range(1, len(bars)):
        held = pos[i - 1] if pos is not None else 1
        r = bars[i][4] / bars[i - 1][4] - 1 if held else cash_d
        if pos is not None and i >= 2 and pos[i - 1] != pos[i - 2]:
            switches += 1
            eq *= 1 - cost
        eq *= 1 + r
        curve.append(eq)
    return curve, switches


def stats(curve, years, in_share, switches):
    rets = [curve[i] / curve[i - 1] - 1 for i in range(1, len(curve))]
    mu = sum(rets) / len(rets)
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)) if len(rets) > 1 else 0
    peak, mdd = curve[0], 0.0
    for e in curve:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return {"cagr": curve[-1] ** (1 / years) - 1 if years > 0 else 0, "mdd": mdd, "sharpe": mu / sd * math.sqrt(252) if sd else 0,
            "in": in_share, "switches": switches / years if years else 0}


def test(bars, vix):
    pos = positions(bars, vix)
    res, halves = {}, {}
    n = len(bars)
    cut = n // 2
    for name, p in [("buy and hold", None)] + list(pos.items()):
        for label, lo, hi in (("all", 0, n), ("first half", 0, cut + 1), ("second half", cut, n)):
            b = bars[lo:hi]
            pp = None if p is None else p[lo:hi]
            yrs = (len(b) - 1) / 252
            curve, sw = equity(b, pp)
            share = 1.0 if pp is None else sum(pp[:-1]) / max(1, len(pp) - 1)
            (res if label == "all" else halves.setdefault(name, {}))[name if label == "all" else label] = stats(curve, yrs, share, sw)
    return res, halves, (bars[0][0], bars[cut][0], bars[-1][0])


def report(symbols, bars_fn=None, vix_fn=None, years=10):
    days = int(years * 252) + 260
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=days))
    vix = {d: c for d, _, _, _, c, _ in (vix_fn or (lambda: data.daily_bars(data.VIX, days=days)))()}
    lines = [f"RISK OVERLAY TEST ({years:g} years; rules fixed in advance; switch cost {_env('GD_BT_SWITCH_COST', 0.001):.2%}; "
             f"cash earns {_env('GD_BT_CASH_RATE', 0.0):.1%} a year)",
             "Rule                CAGR   max drawdown  Sharpe  time in  switches/yr | 1st half CAGR / max DD | 2nd half CAGR / max DD"]
    for s in symbols:
        try:
            bars = bars_fn(s)
            bars = bars[-(int(years * 252) + 1):] if len(bars) > years * 252 else bars
            res, halves, (d0, dm, d1) = test(bars, vix)
        except Exception as e:
            lines.append(f"{s}: no test ({type(e).__name__}: {e})")
            continue
        lines.append(f"{s} ({d0} to {d1}; halves split at {dm})")
        for name, r in res.items():
            h1, h2 = halves[name]["first half"], halves[name]["second half"]
            lines.append(f"  {name:16s} {r['cagr']:+6.1%}  {r['mdd']:+8.1%}     {r['sharpe']:5.2f}   {r['in']:5.0%}   {r['switches']:6.1f}"
                         f"     | {h1['cagr']:+6.1%} / {h1['mdd']:+6.1%}      | {h2['cagr']:+6.1%} / {h2['mdd']:+6.1%}")
    lines.append("Reading: an overlay earns its place if it cuts the max drawdown a lot while keeping most of the CAGR, in BOTH "
                 "halves. Lower CAGR with much lower drawdown can still be worth it; a rule that wins in one half only is luck. "
                 "Taxes not modelled; not financial advice.")
    return "\n".join(lines)
