import math
from datetime import date, timedelta

from gemini_tradingagents import reclaim


def wave(n=900, drift=0.0008, amp=0.06, period=40):
    """An uptrend with regular pullbacks below the SMA20: plenty of fresh reclaims."""
    out, d = [], date(2020, 1, 1)
    for i in range(n):
        c = 100 * math.exp(drift * i) * (1 + amp * math.sin(2 * math.pi * i / period))
        out.append((d.isoformat(), c * 0.998, c * 1.01, c * 0.99, c, 1e6))
        d += timedelta(days=1)
    return out


def test_signals_are_fresh_reclaims_above_the_sma200():
    b = wave()
    sig = reclaim.signals(b)
    assert not any(sig[:200]) and sum(sig) >= 10
    closes = [x[4] for x in b]
    s20 = reclaim._sma(closes, 20)
    i = sig.index(True)
    assert closes[i] > s20[i] and closes[i - 1] <= s20[i - 1]


def test_backtest_trades_and_windows():
    r = reclaim.backtest(wave())
    assert r["n"] >= 10 and len(r["windows"]) == 3 and 0 < r["time_invested"] < 1
    assert {t["exit"] for t in r["trades"]} <= {"stop", "trend", "target", "time"}
    assert r["bh_max_drawdown"] < 0


def test_report_groups_etfs_and_stocks():
    b = wave()
    out = reclaim.report(["QQQ", "AAPL"], bars_fn=lambda s: b, years=3)
    assert "STRATEGY R" in out and "POOLED index ETFs (1)" in out and "POOLED stocks (1)" in out
    assert "Sharpe above holding on" in out
