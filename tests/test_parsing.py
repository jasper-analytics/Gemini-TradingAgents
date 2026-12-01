"""Fixture tests for reading the donors' real outputs (formats taken from their source)."""
import json
import os
import time
from gemini_tradingagents import stages


HDR = "annual_return,max_drawdown,sharpe,total_return,trade_count,win_rate,profit_factor,avg_holding_days,risk_xray_avg_invested,benchmark_return,risk_xray_max_drawdown,excess_return,information_ratio"


def _art(d, row, wf=None):
    (d / "artifacts").mkdir(parents=True)
    (d / "artifacts" / "metrics.csv").write_text(HDR + "\n" + row + "\n", encoding="utf-8")
    if wf:
        (d / "artifacts" / "validation.json").write_text(json.dumps({"walk_forward": wf}), encoding="utf-8")


def test_vibe_answer_from_trace_and_metrics(tmp_path, monkeypatch):
    run_dir = tmp_path / "runs" / "r1"
    _art(run_dir / "s1", "0.1098,-0.156,0.8226,0.6854,24,0.5833,2.5059,18.8,0.357,1.4489,-0.3336,-0.7635,-0.4242",
         {"n_windows": 3, "profitable_windows": 2, "consistency_rate": 0.6667, "sharpe_mean": 0.71,
          "windows": [{"return": 0.21}, {"return": -0.04}, {"return": 0.12}]})
    _art(run_dir / "s2", "0.0123,-0.2355,0.1646,0.0633,48,0.3958,1.1087,5.4,0.205,1.4489,-0.3336,-1.3857,-0.7764")
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: "ANSWER for " + run_id)
    stdout = json.dumps({"status": "success", "run_id": "r1", "run_dir": str(run_dir), "reason": ""})
    out = stages._vibe_answer(stdout, time.time(), ("Donchian breakout", "SMA20 pullback"))
    assert out.startswith("BACKTEST RESULTS") and "The rules are fixed" in out and "may remember this price history" in out
    assert "Strategy 1: Donchian breakout  [s1]" in out and "CAGR +11.0% · Sharpe 0.82" in out
    assert "time invested +35.7%" in out and "buy-and-hold over the same period: total return +144.9%" in out
    assert "walk-forward: 2/3 consecutive windows profitable (mean Sharpe 0.71)" in out and "· return -4.0% ·" in out
    assert "Strategy 2: SMA20 pullback  [s2]" in out and "trades 48" in out and "walk-forward: not reported" in out
    assert "LATEST WINDOW LOST" not in out                    # the last window (+12%) made money
    assert out.rstrip().endswith("ANSWER for r1") and stages.has_metrics(out)


def test_vibe_answer_text_survives_without_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: "just text")
    stdout = json.dumps({"status": "success", "run_id": "r2", "run_dir": str(tmp_path / "none"), "reason": ""})
    assert stages._vibe_answer(stdout, time.time()) == "Vibe-Trading's own answer:\njust text"


def test_tradingagents_usage_line():
    assert stages.ta_usage("A Tauric API key ...\n2m 54s, 129k tokens in, 16.7k out\n") == {
        "input_tokens": 129000, "output_tokens": 16700, "cache_read_tokens": 0, "calls": 1}
    assert stages.ta_usage("no usage here") is None


def test_price_note_follows_price_table():
    from gemini_tradingagents import desk
    from gemini_tradingagents.roles import PRICES
    note = desk.price_note()
    assert all(m in note for m in PRICES) and "until Nov 30" not in note


def test_committee_reads_swarm_run_json(tmp_path, monkeypatch):
    home = tmp_path / ".vibe-home"
    run = home / "swarm" / "runs" / "swarm-1"
    (run / "tasks").mkdir(parents=True)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home))
    monkeypatch.setattr(stages, "_run", lambda name, cmd, env, dry_run, cwd=None: (
        run.joinpath("run.json").write_text(json.dumps({"status": "completed", "final_report": "PM: buy small",
            "tasks": [{"agent_id": "bull_advocate", "summary": "bull case"}, {"agent_id": "bear_advocate", "summary": "bear case"}]}), encoding="utf-8"),
        {"stage": name, "status": "ok", "command": "x", "output": "", "stderr": ""})[1])
    r = stages.committee("AAPL")
    assert "PM: buy small" in r["output"] and "[bull_advocate] bull case" in r["output"] and r["status"] == "ok"


def test_committee_429_is_reported(tmp_path, monkeypatch):
    home = tmp_path / ".vibe-home"
    run = home / "swarm" / "runs" / "swarm-2"
    (run / "tasks").mkdir(parents=True)
    monkeypatch.setenv("VIBE_TRADING_HOME", str(home))

    def fake_run(name, cmd, env, dry_run, cwd=None):
        run.joinpath("run.json").write_text(json.dumps({"status": "failed", "final_report": None, "tasks": []}), encoding="utf-8")
        run.joinpath("tasks", "t.json").write_text(json.dumps({"error": "OpenAIRateLimitError: Error code: 429"}), encoding="utf-8")
        return {"stage": name, "status": "exit 1", "command": "x", "output": "", "stderr": ""}
    monkeypatch.setattr(stages, "_run", fake_run)
    r = stages.committee("AAPL")
    assert r["status"] == "quota (429)" and "429" in r["stderr"]


def test_cli_out_flag_before_a_command(tmp_path, capsys):
    from gemini_tradingagents import cli
    assert cli.main(["--out", str(tmp_path), "score"]) == 0
    assert "No GO calls" in capsys.readouterr().out


def test_plan_found_after_stray_braces():
    from gemini_tradingagents.brain import _json_tail
    plan = '{"direction": "long", "strategies": [{"name": "a", "rules": "b"}], "invalidation": "x"}'
    assert _json_tail("Each strategy is a {name, rules} pair. Fee {5 bps}.\n```json\n" + plan + "\n```")["direction"] == "long"
    assert _json_tail('Draft: {"strategies": []}\nFinal:\n' + plan)["invalidation"] == "x"   # the last plan wins
    assert _json_tail("no plan here {oops}") is None


def test_fallback_says_why(monkeypatch):
    import json
    from gemini_tradingagents import brain, stages
    monkeypatch.setattr(stages, "trading_agents_raw", lambda q, dry_run=False: {
        "stage": "TradingAgents", "status": "ok", "model": "m", "command": "", "output": "long essay, no json", "stderr": ""})

    class LLM:
        def ask(self, *a, **k):
            return json.dumps({"direction": "long", "thesis": "t", "strategies": [{"name": "s", "rules": "r"}], "invalidation": "i"})
    plan, stage = brain.think(LLM(), "AAPL", "snapshot")
    assert stage["status"] == "ok (direct Gemini)" and "no JSON plan" in stage["stderr"] and "long essay" in stage["stderr"]


def test_root_copy_of_last_backtest_is_not_a_strategy(tmp_path, monkeypatch):
    """Vibe copies the last backtest's artifacts into the run root; the 11:25 AAPL report showed it as a second 'Strategy 1'."""
    run_dir = tmp_path / "runs" / "r3"
    s2_row = "0.031,-0.169,0.31,0.168,27,0.444,1.27,15.7,0.336,1.4489,-0.334,-1.281,-0.71"
    _art(run_dir, s2_row)                                                     # root copy, identical to s2
    _art(run_dir / "s1", "-0.023,-0.341,-0.12,-0.111,41,0.512,0.85,7.0,0.229,1.4489,-0.334,-1.56,-0.92")
    _art(run_dir / "s2", s2_row)
    out = stages.backtest_summary(run_dir, ("Pullback", "Donchian"))
    assert out.count("trades 27") == 1 and out.count("Strategy 1:") == 1 and "[.]" not in out
    assert "Strategy 1: Pullback  [s1]" in out and "Strategy 2: Donchian  [s2]" in out
    other = tmp_path / "runs" / "r4"
    _art(other, s2_row)                                                       # a root file with no s-folders
    assert "unlabelled backtest  [.]" in stages.backtest_summary(other, ("Pullback",))


def test_summary_has_period_fees_and_risk_adjusted_buy_and_hold(tmp_path):
    run_dir = tmp_path / "runs" / "r5"
    _art(run_dir / "s1", "0.143,-0.156,0.99,0.957,27,0.556,2.48,18.8,0.402,1.4489,-0.334,-0.492,-0.30")
    (run_dir / "s1" / "config.json").write_text(json.dumps({"commission": 0.0005}), encoding="utf-8")
    # benchmark doubles over 2 years with one 20% dip
    lines = ["timestamp,ret,equity,drawdown,benchmark_equity"]
    from datetime import date, timedelta
    d0, v = date(2024, 1, 1), 100.0
    for i in range(505):
        v = 100 * (2 ** (i / 504)) * (0.8 if 200 <= i < 210 else 1.0)
        lines.append(f"{(d0 + timedelta(days=round(i * 730.5 / 504))).isoformat()},0,1,0,{v}")
    (run_dir / "s1" / "artifacts" / "equity.csv").write_text("\n".join(lines), encoding="utf-8")
    out = stages.backtest_summary(run_dir, ("Donchian",))
    assert "costs included: commission 5 bps per side" in out
    import re
    m = re.search(r"buy-and-hold risk-adjusted \(2024-01-01 to 20\d\d-\d\d-\d\d, 2\.0 years\): CAGR \+([\d.]+)% · Sharpe ([\d.]+) · max drawdown -([\d.]+)%", out)
    assert m and 40 < float(m.group(1)) < 43 and float(m.group(2)) > 1 and 19 < float(m.group(3)) < 21


def test_sec_facts_skip_stale_tags_and_duplicate_dates(monkeypatch):
    from gemini_tradingagents import data
    monkeypatch.setenv("SEC_USER_AGENT", "t t@example.com")
    facts = {"entityName": "Apple Inc.", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [{"end": "2018-09-29", "fp": "FY", "form": "10-K", "val": 265595000000}]}},
        "LongTermDebt": {"units": {"USD": [
            {"end": "2026-09-26", "fp": "FY", "form": "10-K", "val": 78114000000},
            {"end": "2025-09-27", "fp": "FY", "form": "10-K", "val": 90678000000},
            {"end": "2025-09-27", "fp": "Q1", "form": "10-Q", "val": 90700000000},
            {"end": "2025-09-27", "fp": "Q2", "form": "10-Q", "val": 90700000000}]}}}}}
    monkeypatch.setattr(data, "_get", lambda url, ua=None, timeout=30: {"0": {"ticker": "AAPL", "cik_str": 320193}} if "company_tickers" in url else facts)
    monkeypatch.setattr(data.time, "sleep", lambda s: None)
    out = data.sec_facts("AAPL")
    assert "Revenues (USD)" not in out
    assert "2026-09-26 FY 78,114,000,000; 2025-09-27 FY 90,678,000,000" in out and out.count("2025-09-27") == 1


def test_neon_asked_for_as_many_strategies_as_get_tested(monkeypatch):
    from gemini_tradingagents import brain
    seen = {}
    monkeypatch.setattr(stages, "trading_agents_raw", lambda q, dry_run=False: seen.setdefault("q", q) and {
        "stage": "TradingAgents", "status": "not available", "model": "m", "command": "", "output": "", "stderr": ""})
    monkeypatch.setenv("GD_VIBE_MAX_STRATEGIES", "2")

    class LLM:
        def ask(self, *a, **k):
            return json.dumps({"direction": "long", "thesis": "t", "strategies": [{"name": "s", "rules": "r"}], "invalidation": "i"})
    brain.think(LLM(), "AAPL", "snap")
    q = " ".join(seen["q"].split())
    assert "pick exactly 2 simple, mechanical strategies" in q and "only 2 will be backtested" in q and "only on the strategies you list" in q


def test_wilder_rsi_and_atr():
    from gemini_tradingagents import data
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28, 46.00]
    assert abs(data._rsi(closes) - 66.48) < 0.5        # Wilder's classic worked example (RSI ~66.5 after the 16th close)
    bars = [("d", 0, 10 + i % 3, 8, 9, 0) for i in range(30)]
    atr = data._atr(bars)
    assert 2.5 < atr < 4.5                               # true ranges 2..4, Wilder-smoothed


def test_summary_states_full_costs_and_window_dates(tmp_path):
    run_dir = tmp_path / "runs" / "r6"
    _art(run_dir / "s1", "0.154,-0.183,1.09,3.176,73,0.521,2.67,12.7,0.368,13.574,-0.385,-10.398,-0.61",
         {"n_windows": 3, "profitable_windows": 3, "sharpe_mean": 1.1387, "windows": [
             {"window": 1, "start": "2016-11-16", "end": "2020-04-20", "return": 1.032, "sharpe": 1.3, "trades": 25},
             {"window": 3, "start": "2023-08-01", "end": "2026-11-27", "return": 0.318, "sharpe": 0.9, "trades": 24}]})
    (run_dir / "s1" / "config.json").write_text(json.dumps({"commission": 0.0005, "codes": ["AAPL.US"]}), encoding="utf-8")
    out = stages.backtest_summary(run_dir, ("MACD",))
    assert "commission 5 bps + slippage 5 bps per side (10 bps per side, 20 bps round trip)" in out
    assert "window 3: 2023-08-01 to 2026-11-27 · return +31.8% · Sharpe 0.90 · trades 24" in out


def test_brief_and_neon_share_the_same_setup(monkeypatch):
    p = stages.vibe_prompt_fast("AAPL", "x")
    assert '"slippage_us": 0.0005' in p and '"commission": 0.0005' in p
    from gemini_tradingagents import brain
    seen = {}
    monkeypatch.setattr(stages, "trading_agents_raw", lambda q, dry_run=False: seen.setdefault("q", q) and {
        "stage": "TradingAgents", "status": "not available", "model": "m", "command": "", "output": "", "stderr": ""})

    class LLM:
        def ask(self, *a, **k):
            return json.dumps({"direction": "long", "thesis": "t", "strategies": [{"name": "s", "rules": "r"}], "invalidation": "i"})
    brain.think(LLM(), "AAPL", "snap")
    q = " ".join(seen["q"].split())
    assert "10 years of daily bars, 10 bps per side in costs" in q and "do not ask for other fees" in q


def test_sec_facts_label_quarter_and_year_to_date(monkeypatch):
    """Alphabet's 10-Q 'Q3' revenue of 357.3B is the 9-month total; the 3-month quarter must be told apart."""
    from gemini_tradingagents import data
    monkeypatch.setenv("SEC_USER_AGENT", "t t@example.com")
    rev = [{"start": "2026-01-01", "end": "2026-09-30", "fp": "Q3", "form": "10-Q", "val": 357269000000},
           {"start": "2026-07-01", "end": "2026-09-30", "fp": "Q3", "form": "10-Q", "val": 127000000000},
           {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "form": "10-K", "val": 402836000000}]
    old = [{"start": "2025-01-01", "end": "2025-03-31", "fp": "Q1", "form": "10-Q", "val": 90234000000}]
    facts = {"entityName": "Alphabet Inc.", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": rev}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": old}},
        "LongTermDebt": {"units": {"USD": [{"end": "2025-12-31", "fp": "FY", "form": "10-K", "val": 49085000000}]}}}}}
    monkeypatch.setattr(data, "_get", lambda url, ua=None, timeout=30: {"0": {"ticker": "GOOG", "cik_str": 1652044}} if "company_tickers" in url else facts)
    monkeypatch.setattr(data.time, "sleep", lambda s: None)
    out = data.sec_facts("GOOG")
    assert "2026-09-30 Q3 9M 357,269,000,000" in out and "2026-09-30 Q3 3M 127,000,000,000" in out
    assert "2025-12-31 FY 402,836,000,000" in out
    assert "RevenueFromContractWithCustomer" not in out               # last filed 18 months before the newest fact
    assert "LongTermDebt (USD): 2025-12-31 FY 49,085,000,000" in out   # 9 months older than newest: kept


def test_star_outside_copied_range_is_noted_not_flagged():
    from datetime import datetime, timezone
    from gemini_tradingagents import options_map
    read = {"maps": [{"kind": "VEX", "ticker": "GOOG", "as_of": "2026-11-27T12:59:59-05:00", "spot": 272.44,
                      "starred": {"expiry": "2026-12-18", "strike": 375.0, "value_k": -87193.5}}],
            "cells": [{"kind": "VEX", "expiry": "2026-12-18", "strike": 290, "value_k": 49538.8},
                      {"kind": "VEX", "expiry": "2026-12-11", "strike": 260, "value_k": 19650.0}],
            "gamma_regime": "unclear", "read_confidence": "high"}
    r = options_map.check(read, "GOOG", 272.44, now=datetime(2026, 11, 30, 7, 0, tzinfo=timezone.utc), last_bar_date="2026-11-27")
    assert r["read_confidence"] == "high" and r["use"]
    assert any("outside the copied range" in w and "not checked" in w for w in r["warnings"])
    assert not any("may be incomplete" in w for w in r["warnings"])



def test_long_vibe_writeup_is_withheld_when_engine_numbers_exist(tmp_path, monkeypatch):
    """AMD 2026-11-30: Vibe's write-up said +889% for a strategy whose engine files show +80.4%."""
    run_dir = tmp_path / "runs" / "r8"
    _art(run_dir / "s1", "0.061,-0.466,0.35,0.804,68,0.676,1.18,8.5,0.228,59.91,-0.654,-59.106,-0.95")
    essay = "## Executive Summary\nStrategy 1 Total Return +889.54% ... " + "x" * 2000
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: essay)
    stdout = json.dumps({"status": "success", "run_id": "r8", "run_dir": str(run_dir), "reason": ""})
    out = stages._vibe_answer(stdout, time.time(), ("RSI dip",))
    assert "total return +80.4%" in out and "+889.54%" not in out and "left out here" in out
    full = stages.vibe_full_text(stdout, time.time(), ("RSI dip",))
    assert "+889.54%" in full and "total return +80.4%" in full          # kept in full for the -agents.md file
    monkeypatch.setattr(stages, "_vibe_trace_answer", lambda run_id: "DONE s1 s2")
    assert stages._vibe_answer(stdout, time.time(), ("RSI dip",)).endswith("DONE s1 s2")


def test_latest_window_loss_is_flagged_and_recorded(tmp_path):
    run_dir = tmp_path / "runs" / "r2"
    _art(run_dir / "s1", "0.041,-0.226,0.41,0.501,68,0.456,1.33,9.3,0.25,13.01,-0.385,-12.5,-0.97",
         {"n_windows": 3, "profitable_windows": 2, "sharpe_mean": 0.38,
          "windows": [{"return": 0.066, "start": "2016-11-17", "end": "2020-03-23"}, {"return": 0.447},
                      {"return": -0.031, "start": "2023-07-26", "end": "2026-11-30"}]})
    blocks, recs = stages._backtests(run_dir, ("Pullback",))
    assert any("LATEST WINDOW LOST MONEY (-3.1%, 2023-07-26 to 2026-11-30)" in b for b in blocks)
    assert recs[0]["wf_last_return"] == -0.031
