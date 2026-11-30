"""Trailing-stop mode, offline: the backtest replaces reward:risk, GEX walls shrink size, paper uses OTO + trailing stop,
score replays the trail. Numbers come from the 2026-11-30 AAPL (MACD, 14:52) and GOOG (15:10) runs."""
import csv
import json
import os
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

from gemini_tradingagents import desk, laws, options_map, paper, rules, score

TODAY = date(2026, 11, 30)
M = {"atr14": 8.23, "last_close": 358.54, "date": "2026-11-27", "avg_volume_20d": 50_549_110}
COMMITTEE = ("BULL: MACD crossover with Sharpe 1.09. BEAR: 365 GEX wall caps upside, valuation 39.9x, returns decaying "
             "across windows. RISK: gap through stop. PM DECISION: long, size small")
# AAPL 14:52 Strategy 2 (SMA200 + MACD cross), and GOOG 15:10 Strategy 1 (Bollinger reclaim)
AAPL_MACD = {"index": 2, "name": "SMA200 + MACD bull cross", "dir": "s2", "trades": 73, "win_rate": 0.521,
             "profit_factor": 2.67, "profit_loss_ratio": 2.45, "sharpe": 1.09, "cagr": 0.154, "max_drawdown": -0.183,
             "wf_profitable": 3, "wf_windows": 3, "bh_sharpe": 1.06, "bh_max_drawdown": -0.385}
GOOG_BB = {"index": 1, "name": "Bollinger reclaim", "dir": "s1", "trades": 50, "win_rate": 0.62, "profit_factor": 1.07,
           "profit_loss_ratio": 0.66, "sharpe": 0.13, "wf_profitable": 1, "wf_windows": 3}


def trailing_verdict(**kw):
    v = {"decision": "long", "exit_mode": "trailing", "entry": 358.54, "stop": 337.97, "target": None, "strategy": 2,
         "trail_atr": 2.5, "max_hold_days": 30, "p_win": 0.52, "thesis": "Momentum resumption in an uptrend.",
         "edge": "Trend followers re-enter after the MACD cross. Sellers are tax-loss harvesters.",
         "other_side": "call overwriters and tax-loss sellers", "invalidation": "MACD bear cross or trail hit",
         "paid_risks": ["trend"], "unpaid_risks": [], "oos_end": "2026-11-27", "backtest_recent_return": 0.318,
         "backtest_older_return": 0.559, "embargo_bars": 60, "max_lookback_bars": 200, "horizon_bars": 30}
    v.update(kw)
    return desk.add_targets(v)


def gex_map(wall_strike):
    """A used map whose within-6-weeks GEX has its biggest positive strike above spot at wall_strike."""
    return {"use": True, "buckets": {"horizon": {"GEX": {"pos_above": (wall_strike, 7979.7), "pos_below": (350.0, 10737.7)}}}}


def run_laws(v, backtests=(AAPL_MACD,), options=None):
    calc = desk.sizing(v, M, 100_000)
    return laws.check(v, calc, M, 100_000, "AAPL", today=TODAY, committee_text=COMMITTEE, plan_direction="long",
                      backtest_text="window 3: 2023-08-01 to 2026-11-27", backtests=list(backtests), options=options)


def status(res, law):
    return next(x["status"] for x in res if x["law"] == law)


# ---------- hard rules: the evidence gate replaces reward:risk
def test_aapl_macd_passes_the_evidence_bar_without_a_target():
    v = trailing_verdict()
    assert v["target_1"] is None and v["target_2"] is None
    calc = desk.sizing(v, M, 100_000)
    assert calc["reward_risk"] is None and calc["risk_per_unit"] > 20
    verdict, reasons, _ = rules.check(v, calc, 100_000, backtests=[AAPL_MACD])
    assert verdict in ("GO", "GO SMALLER")
    assert any("trailing evidence passes: strategy 2" in r for r in reasons)
    assert not any("reward:risk" in r for r in reasons)


def test_goog_bollinger_fails_the_evidence_bar():
    v = trailing_verdict(strategy=1)
    verdict, reasons, _ = rules.check(v, desk.sizing(v, M, 100_000), 100_000, backtests=[GOOG_BB])
    text = " ".join(reasons)
    assert verdict == "NO-GO"
    assert "1/3 walk-forward windows" in text and "profit factor 1.07 < 1.3" in text and "Sharpe 0.13 < 0.5" in text
    assert "expectancy" not in text      # 0.62 x 0.66 - 0.38 = +0.03: barely positive (profit factor 1.07), fails elsewhere


def test_trailing_needs_a_real_backtest_and_distance():
    v = trailing_verdict(strategy=3)
    assert rules.check(v, desk.sizing(v, M, 100_000), 100_000, backtests=[AAPL_MACD])[0] == "NO-GO"
    v = trailing_verdict(trail_atr=None)
    assert rules.check(v, desk.sizing(v, M, 100_000), 100_000, backtests=[AAPL_MACD])[0] == "NO-GO"


def test_target_mode_unchanged():
    v = desk.add_targets({"decision": "long", "entry": 358.54, "stop": 337.97, "target": 365.0})
    verdict, reasons, _ = rules.check(v, desk.sizing(v, M, 100_000), 100_000)
    assert verdict == "NO-GO" and any("reward:risk 0.31 < minimum 1.5" in r for r in reasons)


# ---------- laws: EV and Kelly from the backtest, fair value not applicable, the GEX wall
def test_laws_use_backtest_odds():
    v, res, f, n = run_laws(trailing_verdict())
    assert status(res, "ev") == "pass" and n["p_backtest"] == 0.521
    assert abs(n["ev_r"] - ((0.52 - 0.05) * 2.45 - (1 - 0.47))) < 1e-9     # min(judge 0.52, backtest 0.521) - 5% margin
    assert status(res, "value") == "pass" and n["kelly"] > 0
    assert {x["law"] for x in res} == {k for k, _, _ in laws.LAWS}


def test_wall_within_1r_halves_size():
    v, res, f, n = run_laws(trailing_verdict(), options=gex_map(365.0))
    assert status(res, "wall") == "cut" and abs(n["wall_r"] - (365 - 358.54) / (358.54 - 337.97)) < 1e-9
    assert f <= 0.5


def test_wall_beyond_1r_or_no_map_does_not_cut():
    _, res, _, _ = run_laws(trailing_verdict(), options=gex_map(385.0))      # 1.29R away
    assert status(res, "wall") == "pass"
    _, res, _, _ = run_laws(trailing_verdict(), options=None)
    assert status(res, "wall") == "pass"


def test_trailing_without_backtest_numbers_fails_closed():
    v, res, f, _ = run_laws(trailing_verdict(), backtests=[])
    assert v == "NO-GO" and status(res, "data") == "fail"


# ---------- expiry buckets for 3-month heatmaps
def test_three_month_map_is_split_by_expiry():
    cells = [{"kind": "GEX", "expiry": "2026-12-04", "strike": 365, "value_k": 9900},     # 7 days: near-term wall
             {"kind": "GEX", "expiry": "2026-12-04", "strike": 350, "value_k": 6000},
             {"kind": "GEX", "expiry": "2026-12-31", "strike": 370, "value_k": 3000},     # 34 days
             {"kind": "GEX", "expiry": "2027-02-19", "strike": 380, "value_k": 20000}]    # 84 days: beyond the horizon
    read = {"maps": [{"kind": "GEX", "ticker": "AAPL", "as_of": "2026-11-27T12:59:59-05:00", "spot": 358.54}],
            "cells": cells, "gamma_regime": "unclear", "read_confidence": "high"}
    r = options_map.check(read, "AAPL", 358.54, now=datetime(2026, 11, 29, 17, tzinfo=timezone.utc), last_bar_date="2026-11-27")
    b = r["buckets"]
    assert set(b) == {"up to 2 weeks", "2 to 6 weeks", "over 6 weeks", "horizon"}
    assert b["horizon"]["GEX"]["pos_above"][0] == 365          # the Feb 380 wall does not count for a 2-6 week trade
    assert r["computed"]["GEX"]["pos_above"][0] == 380         # but the all-expiry view still shows it
    t = options_map.as_text({**r, "model": "m"})
    assert "GEX by time to expiry" in t and "over 6 weeks: near spot" in t


# ---------- paper orders
def order(**kw):
    o = {"symbol": "AAPL", "side": "buy", "qty": 12.7, "entry": 358.54, "stop": 337.97, "target_1": None, "target_2": None,
         "target": None, "verdict": "GO SMALLER", "exit_mode": "trailing", "trail_atr": 2.5, "trail_amount": 20.58}
    o.update(kw)
    return o


def test_trailing_trade_is_one_gtc_oto_order():
    orders, err = paper.build_orders(order())
    assert err is None and len(orders) == 1
    o = orders[0]
    assert o["order_class"] == "oto" and o["time_in_force"] == "gtc" and "take_profit" not in o
    assert o["qty"] == "12" and o["stop_loss"] == {"stop_price": "337.97"}
    assert paper.guard(orders, order(), 100_000, 20, paper.PAPER_ORDERS_URL) is None
    bad = [dict(o, take_profit={"limit_price": "400.00"})]
    assert "OTO" in paper.guard(bad, order(), 100_000, 20, paper.PAPER_ORDERS_URL)


def test_brackets_are_gtc_so_stops_survive_the_first_day():
    orders, _ = paper.build_orders(order(exit_mode="target", target_1=379.11, target_2=389.40, target=389.40))
    assert all(o["time_in_force"] == "gtc" and o["order_class"] == "bracket" for o in orders)


def _saved(tmp_path, o):
    (tmp_path / "AAPL-latest.order.json").write_text(json.dumps({"order": o, "final": "GO SMALLER"}), encoding="utf-8")


def test_trail_waits_for_the_fill(tmp_path, monkeypatch, capsys):
    _saved(tmp_path, order())
    monkeypatch.setenv("ALPACA_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET", "s")
    monkeypatch.setattr(paper, "_alpaca", lambda path, k, s: None)
    assert paper.trail("AAPL", tmp_path, send=True) == 0 and "has not filled" in capsys.readouterr().out


def test_trail_swaps_the_stop_and_restores_it_on_failure(tmp_path, monkeypatch, capsys):
    _saved(tmp_path, order())
    monkeypatch.setenv("ALPACA_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET", "s")
    monkeypatch.setattr(paper, "_alpaca", lambda path, k, s: {"qty": "12"} if "positions" in path else
                        [{"id": "stop-1", "type": "stop", "side": "sell"}, {"id": "other", "type": "limit", "side": "sell"}])
    calls = []

    def write(method, path, k, s, body=None):
        calls.append((method, path, body))
        return {"id": "trail-1", "status": "new"}
    monkeypatch.setattr(paper, "_alpaca_write", write)
    assert paper.trail("AAPL", tmp_path, send=True) == 0
    assert calls[0] == ("DELETE", "/v2/orders/stop-1", None)
    assert calls[1][2] == {"symbol": "AAPL", "qty": "12", "side": "sell", "type": "trailing_stop", "time_in_force": "gtc",
                           "trail_price": "20.58"}
    calls.clear()

    def refuse_trailing(method, path, k, s, body=None):
        calls.append((method, path, body))
        if body and body.get("type") == "trailing_stop":
            raise urllib.error.HTTPError(path, 422, "no", {}, None)
        return {}
    monkeypatch.setattr(paper, "_alpaca_write", refuse_trailing)
    assert paper.trail("AAPL", tmp_path, send=True) == 1
    assert calls[-1][2]["type"] == "stop" and calls[-1][2]["stop_price"] == "337.97"
    assert "was put back" in capsys.readouterr().out


def test_trail_refuses_a_fixed_target_trade(tmp_path, monkeypatch):
    _saved(tmp_path, order(exit_mode="target"))
    assert paper.trail("AAPL", tmp_path) == 1


# ---------- score: replay the trailing stop
def call(**kw):
    c = {"date": date(2026, 11, 27), "side": "long", "entry": 100.0, "stop": 95.0, "trail": 5.0, "max_hold": 30, "p": 0.5}
    c.update(kw)
    return c


def bar(d, o, h, l, c):
    return (d, o, h, l, c, 1e6)


def test_trail_locks_in_a_winner():
    bars = [bar("2026-11-30", 100, 106, 99, 105), bar("2026-12-01", 105, 111, 104, 110),   # stop rises to 105
            bar("2026-12-02", 110, 110, 104, 106)]                                          # low 104 hits 105: exit 105
    assert score.resolve(call(), bars) == ("win", date(2026, 12, 2))


def test_trail_stop_first_is_a_loss_and_gaps_fill_at_the_open():
    bars = [bar("2026-11-30", 93, 94, 92, 93)]          # gap below the 95 stop: filled at the 93 open
    assert score.resolve(call(), bars) == ("loss", date(2026, 11, 30))


def test_time_stop_exits_at_the_close():
    bars = [bar("2026-11-30", 100, 101, 99, 100.5), bar("2026-12-01", 100.5, 102, 100, 101.5)]
    assert score.resolve(call(max_hold=2), bars) == ("win", date(2026, 12, 1))


def test_short_trail_mirrors():
    bars = [bar("2026-11-30", 100, 101, 94, 95), bar("2026-12-01", 95, 101, 94, 100)]    # stop falls to 100, high 101 hits it
    assert score.resolve(call(side="short", stop=105.0), bars) == ("loss", date(2026, 12, 1))


def test_journal_records_trailing_and_score_reads_it(tmp_path):
    r = {"generated": "2026-11-27 21:00 UTC", "symbol": "AAPL", "final": "GO SMALLER", "judge": trailing_verdict(),
         "rules": {"verdict": "GO"}, "laws": {"verdict": "GO SMALLER", "results": [], "numbers": {"ev_r": 0.62}},
         "order": order(), "options_stage": None}
    j = tmp_path / "journal.csv"
    laws.journal(j, r)
    row = next(csv.DictReader(j.open(encoding="utf-8")))
    assert row["exit_mode"] == "trailing" and row["trail"] == "20.58" and row["max_hold_days"] == "30"
    cs = score.calls(j)
    assert len(cs) == 1 and cs[0]["trail"] == 20.58 and cs[0]["t1"] is None


def test_old_journal_gets_new_columns_and_keeps_rows(tmp_path):
    import csv
    j = tmp_path / "journal.csv"
    j.write_text("time_utc,symbol,final\nold,MSFT,GO\n", encoding="utf-8")
    laws.journal(j, {"generated": "x", "symbol": "AAPL", "final": "NO-GO", "judge": {}, "laws": {}, "rules": {}})
    rows = list(csv.DictReader(j.open(encoding="utf-8")))
    head = j.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert head[:3] == ["time_utc", "symbol", "final"] and "vol_state" in head and "gex_map" in head
    assert [(r["time_utc"], r["symbol"], r["final"]) for r in rows] == [("old", "MSFT", "GO"), ("x", "AAPL", "NO-GO")]
    assert rows[0]["vol_state"] == ""


def test_desk_end_to_end_trailing(monkeypatch):
    from gemini_tradingagents import data, pine, stages
    from tests.test_desk import FakeLLM, _patch, _tmp
    _patch(monkeypatch, {})
    monkeypatch.setattr(stages, "vibe_trading", lambda sym, dry_run=False, deep=False, plan="", iters=None, names=(): {
        "stage": "Vibe-Trading", "status": "ok", "model": "m", "command": "c", "output": "Sharpe 1.09 CAGR 0.154",
        "stderr": "", "backtests": [dict(AAPL_MACD, index=1)]})
    m = data.metrics(data.daily_bars("TEST"))
    e = m["last_close"]
    v = trailing_verdict(strategy=1, entry=e, stop=round(e - 2.5 * m["atr14"], 2))
    llm = FakeLLM({**{k: x for k, x in v.items() if k not in ("target_1", "target_2")}, "verdict": "GO", "reasons": ["r"]})
    out = _tmp()
    r = desk.run(llm, "TEST", out, capital=100_000)
    assert any("trailing evidence passes: strategy 1" in x for x in r["rules"]["reasons"])
    assert r["final"] == "GO SMALLER"           # judge GO, then the 20% position cap and the embargo law cut the size
    assert r["order"] and r["order"]["exit_mode"] == "trailing" and r["order"]["trail_amount"] == round(2.5 * m["atr14"], 2)
    md = desk.report_md(r, "")
    assert "exit: trailing stop 2.5 x ATR14 from the highest close (strategy 1, time stop 30 days), no fixed target" in md
    s = pine.write(r, out, "x").read_text(encoding="utf-8")
    assert "TRAILING stop 2.5 x ATR" in s and "{{" not in s


def test_signal_on_last_bar_is_reported(tmp_path):
    from gemini_tradingagents import stages
    from tests.test_parsing import _art
    run_dir = tmp_path / "runs" / "r7"
    row = "0.13,-0.504,0.52,2.392,168,0.369,1.32,6.2,0.414,59.91,-0.654,-57.52,-0.85"
    _art(run_dir / "s1", row)
    _art(run_dir / "s2", row.replace("168", "65"))
    (run_dir / "s1" / "artifacts" / "target_positions.csv").write_text(
        "timestamp,AMD.US\n2026-11-20,0.0\n2026-11-24,1.0\n2026-11-25,1.0\n2026-11-27,1.0\n", encoding="utf-8")
    (run_dir / "s2" / "artifacts" / "positions.csv").write_text(
        "timestamp,AMD.US\n2026-11-25,1.0\n2026-11-26,0.0\n2026-11-27,0.0\n", encoding="utf-8")
    out = stages.backtest_summary(run_dir, ("EMA10 reclaim", "Pullback"))
    assert "signal on the last bar (2026-11-27): LONG, held since 2026-11-24 (3 bars)" in out
    assert "signal on the last bar (2026-11-27): flat, no position (flat since 2026-11-26)" in out
    recs = stages.backtest_records(run_dir, ("EMA10 reclaim", "Pullback"))
    assert recs[0]["signal_now"] == "long" and recs[1]["signal_now"] == "flat"


def test_judge_told_to_use_trailing_for_signal_exits():
    from gemini_tradingagents import judge
    t = " ".join(judge.INSTRUCTION.split())
    assert "do not reject it for reward:risk against a target it does not use" in t
    assert "whose signal is on now" in t
