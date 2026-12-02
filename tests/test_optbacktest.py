from datetime import date

from gemini_tradingagents import optbacktest
from tests.test_templates import pit_case


def test_monthly_and_strike():
    assert optbacktest.monthly_on_or_after(date(2026, 12, 2)) == date(2026, 12, 18)
    assert optbacktest.monthly_on_or_after(date(2026, 12, 19)) == date(2027, 1, 15)
    k, g = optbacktest.pick_strike(100.0, 60, 0.2)
    assert k < 100 and abs(g["delta"] - 0.6) < 0.05


def test_option_trade_wins_less_when_vol_is_crushed():
    t = {"entry_date": "2026-03-02", "exit_date": "2026-03-16", "entry_px": 100.0, "exit_px": 108.0, "stop": 96.0, "r": 2.0}
    o = optbacktest.option_trade(t, 0.35, 0.22, 20)
    assert o["pnl_live"] > 0 and o["r_fixed"] > o["r_live"]           # the IV drop cost part of the gain
    assert o["dte"] >= 56 and 0.55 <= o["delta"] <= 0.65


def test_report_replays_the_shares_trades():
    bars, vix = pit_case()
    out = optbacktest.report(["AAA", "SPY"], lambda s: bars, lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=1)
    assert "AAA (IV = VIX x 1.00): 1 trades" in out and "calls (IV moves)" in out and "POOLED" in out
    assert "Worst option trades" in out
