from gemini_tradingagents import cashsim
from tests.test_templates import pit_case


def T(sym, d0, d1, e, s, x):
    return {"symbol": sym, "entry_date": d0, "exit_date": d1, "entry_px": e, "stop": s, "exit_px": x}


def test_risk_cap_cash_and_commission(monkeypatch):
    monkeypatch.setenv("GD_MAX_RISK_PCT", "1.5")
    monkeypatch.setenv("GD_MAX_POSITION_PCT", "50")
    monkeypatch.setenv("GD_BT_COMMISSION", "1")
    monkeypatch.setattr(cashsim.templates, "COST", 0.0)
    trades = [T("IWM", "2024-01-02", "2024-01-20", 200.0, 190.0, 220.0),     # $30 risk -> 3 shares, $600
              T("QQQ", "2024-01-05", "2024-01-25", 400.0, 399.0, 401.0),     # tight stop: 30 shares wanted, cap 50% / cash
              T("DIA", "2024-01-06", "2024-01-26", 400.0, 390.0, 380.0)]     # no cash left while both are open
    r = cashsim.simulate(trades, 2000)
    a, b = r["taken"][0], r["taken"][1]
    assert abs(a["shares"] - 3) < 1e-9 and abs(a["pnl"] - (60 - 2)) < 1e-9
    assert b["capped"] and abs(b["value"] - 1000) < 1e-6                 # 50% of $2,000
    dia = [x for x in r["log"] if x["symbol"] == "DIA"][0]
    assert dia["taken"] and abs(dia["value"] - 400) < 1e-6                # only $400 of cash left
    monkeypatch.setenv("GD_WHOLE_SHARES", "1")
    r = cashsim.simulate(trades, 2000)
    assert [x["taken"] for x in r["log"]] == [True, True, True] and r["log"][2]["shares"] == 1


def test_report_runs_on_the_template_trades(monkeypatch):
    monkeypatch.setenv("GD_CAPITAL", "2000")
    bars, vix = pit_case()
    out = cashsim.report(["AAA"], bars_fn=lambda s: bars, vix_fn=lambda: [(d, 0, 0, 0, c, 0) for d, c in vix.items()], years=1)
    assert "start $2,000" in out and "1 trades" in out and "By year:" in out
