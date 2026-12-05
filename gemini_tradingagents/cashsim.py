"""Playbook A in a small cash account: the shares backtest's trades, replayed in dollars on one shared account.

Every symbol's trades go through one account in date order, the way you would take them:
- risk per trade = GD_MAX_RISK_PCT (1.0) of current equity; shares = risk / (entry - stop);
- the position is capped at GD_MAX_POSITION_PCT (20) of equity and by the cash not already in an open position
  (a cash account has no margin); a trade with no cash left is skipped;
- GD_WHOLE_SHARES=1 rounds shares down, and skips a trade when not even one share fits;
- GD_BT_COMMISSION (1.00 USD) per order, two orders a trade; the shares test's 10 bps per side stays on top;
- the entry, the exit and any gap through the stop are the shares test's own prices.
Settlement (T+1) is not modelled: the test only reuses cash from trades already closed on an earlier day.
"""
import math
from datetime import date

from . import data, templates
from .optrade import _env


def simulate(trades, capital):
    """trades: dicts with symbol, entry_date, exit_date, entry_px, stop, exit_px. Returns the account's history."""
    from .rules import account, mandate
    m, whole = mandate(), account()["whole_shares"]
    comm = _env("GD_BT_COMMISSION", 1.0)
    cost = templates.COST
    eq, open_, log, curve = capital, [], [], [(None, capital)]
    events = sorted(trades, key=lambda t: (t["entry_date"], t["symbol"]))
    for t in events:
        # close everything that exited before this entry (cash from a same-day exit is not reused)
        for o in sorted([o for o in open_ if o["exit_date"] < t["entry_date"]], key=lambda o: o["exit_date"]):
            eq += o["pnl"]
            open_.remove(o)
            curve.append((o["exit_date"], eq))
        entry = t["entry_px"] * (1 + cost)
        per = entry - t["stop"]
        if per <= 0:
            continue
        cash_free = eq - sum(o["value"] for o in open_)
        cap = min(eq * m["max_position_pct"] / 100, cash_free)
        if m.get("sizing") == "levels":       # stop as a price level only: size by the position cap
            sh = max(cap, 0) / entry
            risk = sh * per
        else:
            risk = eq * m["max_risk_pct"] / 100
            sh = risk / per
        capped = sh * entry > cap
        sh = min(sh, max(cap, 0) / entry)
        if whole:
            sh = math.floor(sh + 1e-9)
        row = {**t, "risk_plan": risk, "capped": capped}
        if sh <= 0 or (not whole and sh * entry < 1):
            log.append({**row, "taken": False, "why": "no cash left" if cash_free < entry else "under one share"})
            continue
        px_out = t["exit_px"] * (1 - cost)
        pnl = sh * (px_out - entry) - 2 * comm
        o = {**row, "taken": True, "shares": sh, "value": sh * entry, "pnl": pnl, "risk_real": sh * per,
             "r_dollars": pnl / risk if risk else 0}
        open_.append(o)
        log.append(o)
    for o in sorted(open_, key=lambda o: o["exit_date"]):
        eq += o["pnl"]
        curve.append((o["exit_date"], eq))
    peak, mdd, mdd_usd = capital, 0.0, 0.0
    for _, e in curve:
        peak = max(peak, e)
        mdd, mdd_usd = min(mdd, e / peak - 1), min(mdd_usd, e - peak)
    taken = [x for x in log if x["taken"]]
    return {"start": capital, "end": eq, "log": log, "taken": taken, "curve": curve, "max_dd": mdd, "max_dd_usd": mdd_usd,
            "commission": 2 * comm * len(taken)}


def report(symbols, capital=None, bars_fn=None, vix_fn=None, years=10):
    from .rules import account, mandate
    capital = float(capital or account()["capital"])
    days = int(years * 252) + 60
    bars_fn = bars_fn or (lambda s: data.daily_bars(s, days=days))
    vix = {d: c for d, _, _, _, c, _ in (vix_fn or (lambda: data.daily_bars(data.VIX, days=days)))()}
    trades, lines = [], []
    for s in symbols:
        try:
            bt = templates.backtest(bars_fn(s), vix)
        except Exception as e:
            lines.append(f"{s}: no test ({type(e).__name__}: {e})")
            continue
        trades += [{**t, "symbol": s} for t in bt["trades"]]
    m = mandate()
    r = simulate(trades, capital)
    tk = r["taken"]
    head = (f"PLAYBOOK A IN A CASH ACCOUNT ({years:g} years, {', '.join(symbols)} through one account): start ${capital:,.0f}, "
            f"risk {m['max_risk_pct']:g}% of equity, position cap {m['max_position_pct']:g}%, "
            f"{'whole' if account()['whole_shares'] else 'fractional'} shares, ${_env('GD_BT_COMMISSION', 1.0):.2f} per order")
    out = [head] + lines
    if not tk:
        out.append("No trades taken.")
        return "\n".join(out)
    yrs = max(years, 1e-9)
    pnl = [x["pnl"] for x in tk]
    wins = [p for p in pnl if p > 0]
    gl = -sum(p for p in pnl if p <= 0)
    skipped = [x for x in r["log"] if not x["taken"]]
    capped = sum(x["capped"] for x in tk)
    out += [f"End ${r['end']:,.0f} ({r['end'] / capital - 1:+.1%} total, {(r['end'] / capital) ** (1 / yrs) - 1:+.1%} a year) · "
            f"{len(tk)} trades ({len(tk) / yrs:.1f} a year) · win {len(wins) / len(tk):.0%} · profit factor "
            f"{'inf' if not gl else format(sum(wins) / gl, '.2f')}",
            f"Average ${sum(pnl) / len(tk):+,.2f} a trade (planned risk ${sum(x['risk_plan'] for x in tk) / len(tk):,.0f}) · "
            f"best ${max(pnl):+,.0f} · worst ${min(pnl):+,.0f} · commissions ${r['commission']:,.0f} "
            f"({r['commission'] / max(1e-9, sum(wins)):.0%} of gross wins)",
            f"Max drawdown {r['max_dd']:.1%} (${r['max_dd_usd']:,.0f}) · position cap cut the size on {capped}/{len(tk)} trades · "
            f"skipped {len(skipped)} (" + ", ".join(sorted({x['why'] for x in skipped})) + ")" if skipped else
            f"Max drawdown {r['max_dd']:.1%} (${r['max_dd_usd']:,.0f}) · position cap cut the size on {capped}/{len(tk)} trades · none skipped"]
    by = {}
    for x in tk:
        by.setdefault(x["symbol"], []).append(x["pnl"])
    out.append("By symbol: " + " · ".join(f"{s} {len(v)} trades ${sum(v):+,.0f}" for s, v in by.items()))
    yearly = {}
    for x in tk:
        yearly[x["exit_date"][:4]] = yearly.get(x["exit_date"][:4], 0) + x["pnl"]
    out.append("By year: " + " · ".join(f"{y} ${v:+,.0f}" for y, v in sorted(yearly.items())))
    out.append("Settlement (T+1) and taxes are not modelled; past signals are no promise. Not financial advice.")
    return "\n".join(out)
