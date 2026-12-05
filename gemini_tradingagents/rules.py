"""Hard risk rules in plain Python. They run before the Carbon risk manager and win over it:
the model can tighten (veto, cut size) but can never loosen a rule.

Idea from kweinmeister/agentic-trading (Apache-2.0, RiskGuard + rules.py) and HKUDS/Vibe-Trading (MIT, mandate limits
+ kill switch). Reimplemented, no code copied.
"""
import os
from pathlib import Path

ORDER = {"NO-GO": 0, "GO SMALLER": 1, "GO": 2}


def account():
    """GD_ACCOUNT: cash (default; shares and long options, no shorting, no margin) or prop (the prop firm's options
    rules in the translator). GD_CAPITAL: account size when --capital is not given. GD_WHOLE_SHARES=1: round share
    counts down (for a broker without fractional shares)."""
    mode = (os.environ.get("GD_ACCOUNT") or "cash").strip().lower()
    try:
        cap = float(os.environ.get("GD_CAPITAL") or 10_000)
    except ValueError:
        cap = 10_000.0
    return {"mode": "prop" if mode == "prop" else "cash", "capital": cap,
            "whole_shares": (os.environ.get("GD_WHOLE_SHARES") or "0").strip() not in ("0", "", "false", "no")}


def levels_sizing(m=None):
    return (m or mandate()).get("sizing") == "levels"


def mandate():
    f = lambda k, d: float(os.environ.get(k, d))
    return {
        # GD_SIZING: risk (default: size so the loss at the stop is GD_MAX_RISK_PCT of capital, capped at the position
        # limit) or levels (the stop is a price level only; size = GD_MAX_POSITION_PCT of capital, no risk cap)
        "sizing": (os.environ.get("GD_SIZING") or "risk").strip().lower(),
        "max_risk_pct": f("GD_MAX_RISK_PCT", 1.0),          # loss at stop, % of capital (risk sizing only)
        "max_position_pct": f("GD_MAX_POSITION_PCT", 20.0),  # position value, % of capital
        "min_reward_risk": f("GD_MIN_REWARD_RISK", 1.5),
        "min_stop_atr": f("GD_MIN_STOP_ATR", 0.5),           # stop must be at least this many ATRs away
        "max_entry_gap_pct": f("GD_MAX_ENTRY_GAP_PCT", 3.0),  # entry no further than this from last close
        "max_daily_loss_pct": f("GD_MAX_DAILY_LOSS_PCT", 2.0),
        "kill_switch_file": os.environ.get("GD_KILL_SWITCH", "KILL"),
        # trailing-stop trades: the strategy's backtest replaces reward:risk (costs are already in the backtest)
        "trail_min_trades": f("GD_TRAIL_MIN_TRADES", 30),
        "trail_min_window_share": f("GD_TRAIL_MIN_WINDOW_SHARE", 2 / 3),
        "trail_min_profit_factor": f("GD_TRAIL_MIN_PROFIT_FACTOR", 1.3),
        "trail_min_sharpe": f("GD_TRAIL_MIN_SHARPE", 0.5),
        # the strategy a trade follows must have made money in its most recent walk-forward window (0 turns this off)
        "need_last_window": f("GD_NEED_LAST_WINDOW", 1),
        # its signal must be fresh: at most this many bars old, or the entry within GD_STALE_ENTRY_ATR of the signal
        # bar's close (0 turns this off)
        "max_signal_age": f("GD_MAX_SIGNAL_AGE", 3),
        "stale_entry_atr": f("GD_STALE_ENTRY_ATR", 0.5),
    }


def trailing_evidence(plan, backtests, m=None):
    """Reasons the trailing trade's strategy fails the evidence bar ([] = passes), and the record used."""
    m = m or mandate()
    try:
        n = int(float(plan.get("strategy")))
    except (TypeError, ValueError):
        return ["trailing exit needs the number of the backtested strategy it follows"], None
    rec = next((b for b in backtests or [] if b.get("index") == n), None)
    if not rec:
        return [f"strategy {n} has no backtest in this run"], None
    out = []
    g = lambda k: rec.get(k)
    if (g("trades") or 0) < m["trail_min_trades"]:
        out.append(f"strategy {n}: {g('trades') or 0:.0f} trades < {m['trail_min_trades']:.0f}")
    if not g("wf_windows") or (g("wf_profitable") or 0) / g("wf_windows") < m["trail_min_window_share"] - 1e-9:
        out.append(f"strategy {n}: {g('wf_profitable') or 0:.0f}/{g('wf_windows') or 0:.0f} walk-forward windows profitable "
                   f"< {m['trail_min_window_share']:.0%}")
    if (g("profit_factor") or 0) < m["trail_min_profit_factor"]:
        out.append(f"strategy {n}: profit factor {g('profit_factor') or 0:.2f} < {m['trail_min_profit_factor']}")
    if (g("sharpe") or 0) < m["trail_min_sharpe"]:
        out.append(f"strategy {n}: Sharpe {g('sharpe') or 0:.2f} < {m['trail_min_sharpe']}")
    if m["need_last_window"] and g("wf_last_return") is not None and g("wf_last_return") < 0:
        out.append(f"strategy {n}: lost {g('wf_last_return') * 100:+.1f}% in its latest walk-forward window")
    p, b = g("win_rate"), g("profit_loss_ratio")
    if p is None or b is None or p * b - (1 - p) <= 0:
        out.append(f"strategy {n}: expectancy per trade not positive (win rate {p}, win/loss ratio {b})")
    return out, rec


def check(plan, calc, capital, day_pnl_pct=0.0, backtests=None):
    """Returns (verdict, reasons, size_factor). size_factor < 1 means 'cut the position to this fraction'."""
    m = mandate()
    reasons, verdict, factor = [], "GO", 1.0
    if Path(m["kill_switch_file"]).exists():
        return "NO-GO", [f"kill switch file '{m['kill_switch_file']}' exists: all new trades blocked"], 0.0
    if day_pnl_pct <= -m["max_daily_loss_pct"]:
        return "NO-GO", [f"daily loss {day_pnl_pct:.2f}% hit the {m['max_daily_loss_pct']}% limit"], 0.0
    if plan.get("decision") not in ("long", "short"):
        return "NO-GO", ["strategist chose no trade"], 0.0
    if plan.get("decision") == "short" and account()["mode"] == "cash":
        return "NO-GO", ["cash account: shorting is not possible; a bearish view can only be a long put (see the options "
                         "section)"], 0.0
    if not calc:
        return "NO-GO", ["plan has no complete entry/stop/target, so risk cannot be computed"], 0.0
    trailing = plan.get("exit_mode") == "trailing"
    e, s = float(plan["entry"]), float(plan["stop"])
    if trailing:
        if not ((s < e) if plan["decision"] == "long" else (e < s)):
            return "NO-GO", [f"levels do not fit a {plan['decision']}: entry {e}, initial stop {s}"], 0.0
        try:
            ta = float(plan.get("trail_atr"))
        except (TypeError, ValueError):
            ta = 0.0
        if ta <= 0:
            return "NO-GO", ["trailing exit without a trailing distance (trail_atr)"], 0.0
        gaps, rec = trailing_evidence(plan, backtests, m)
        if gaps:
            verdict = "NO-GO"
            reasons += [f"trailing evidence: {x}" for x in gaps]
        else:
            reasons.append(f"trailing evidence passes: strategy {rec['index']} ({rec['name']}): {rec['trades']:.0f} trades, "
                           f"{rec['wf_profitable']:.0f}/{rec['wf_windows']:.0f} windows, profit factor {rec['profit_factor']:.2f}, "
                           f"Sharpe {rec['sharpe']:.2f}")
    else:
        t = float(plan["target"])
        side_ok = (s < e < t) if plan["decision"] == "long" else (t < e < s)
        if not side_ok:
            return "NO-GO", [f"levels do not fit a {plan['decision']}: entry {e}, stop {s}, target {t}"], 0.0
        try:
            rec = next((b for b in backtests or [] if b.get("index") == int(float(plan.get("strategy")))), None)
        except (TypeError, ValueError):
            rec = None
        if m["need_last_window"] and rec and rec.get("wf_last_return") is not None and rec["wf_last_return"] < 0:
            verdict = "NO-GO"
            reasons.append(f"strategy {rec['index']} lost {rec['wf_last_return'] * 100:+.1f}% in its latest walk-forward window")
        rr = calc.get("reward_risk") or 0
        if rr < m["min_reward_risk"]:
            verdict = "NO-GO"
            reasons.append(f"reward:risk {rr:.2f} < minimum {m['min_reward_risk']}")
    st = calc.get("stop_in_atr")
    if st is not None and st < m["min_stop_atr"]:
        verdict = "NO-GO"
        reasons.append(f"stop is {st:.2f} ATR away, inside normal noise (min {m['min_stop_atr']} ATR)")
    if abs(calc.get("entry_vs_last_pct", 0)) > m["max_entry_gap_pct"]:
        verdict = "NO-GO"
        reasons.append(f"entry is {calc['entry_vs_last_pct']:+.2f}% from last close (max {m['max_entry_gap_pct']}%)")
    pos = calc.get("position_pct_capital", 0)
    if pos > m["max_position_pct"]:
        factor = m["max_position_pct"] / pos
        if verdict == "GO":
            verdict = "GO SMALLER"
        reasons.append(f"position {pos:.1f}% of capital > cap {m['max_position_pct']}%: cut to {factor:.0%} of size")
    if not reasons or all(x.startswith("trailing evidence passes") for x in reasons):
        reasons.append("all hard rules pass")
    return verdict, reasons, factor


def combine(rule_verdict, model_verdict):
    """The stricter verdict wins."""
    a, b = ORDER.get(rule_verdict, 0), ORDER.get(model_verdict, 0)
    return rule_verdict if a <= b else model_verdict


def signal_age(plan, backtests, bars, atr):
    """A trade that follows a backtested strategy must catch its signal near the start: the backtest's edge comes
    from entries at the signal, not weeks into it. Returns None when fine, else the reason for NO-GO."""
    m = mandate()
    if not m["max_signal_age"] or plan.get("decision") not in ("long", "short"):
        return None
    try:
        n = int(float(plan.get("strategy")))
    except (TypeError, ValueError):
        return None
    rec = next((b for b in backtests or [] if b.get("index") == n), None)
    if not rec or rec.get("signal_bars") is None or rec.get("signal_now") != plan.get("decision"):
        return None
    age = int(rec["signal_bars"])
    if age <= m["max_signal_age"]:
        return None
    since = rec.get("signal_since")
    sig_close = next((b[4] for b in bars or [] if b[0] == since), None)
    entry = plan.get("entry")
    if sig_close is not None and entry is not None and atr and abs(float(entry) - sig_close) <= m["stale_entry_atr"] * atr:
        return None
    where = f"; entry {float(entry):.2f} vs {sig_close:.2f} at the signal" if sig_close is not None and entry is not None else ""
    return (f"strategy {n}'s signal is {age} bars old (since {since}{where}): its backtest edge is for entries at the "
            f"signal, so wait for a fresh one (at most {m['max_signal_age']:g} bars, or within {m['stale_entry_atr']:g} ATR of the signal close)")
