"""Scenarios: checklists, breaks and plays recomputed from daily bars and maps; levels sizing across the desk."""
import json
import shutil
from pathlib import Path

from gemini_tradingagents import scenario

EX = Path(scenario.__file__).parent / "scenarios" / "dip-then-pin-2026-12.json"
B = lambda d, o, h, l, c: [d, o, h, l, c, 0]
DAYS = ["2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11",
        "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]
# the path played out: VIX spikes to 25.4 and comes back, SPX dips to 7,160 and rallies to 7,505, QQQ to 631 then 659
VIX = [21.67, 23.0, 24.1, 23.5, 22.0, 21.0, 20.4, 19.7, 19.2, 18.6, 18.2]
VIX_H = [22, 23.5, 25.4, 24.0, 22.5, 21.5, 20.8, 20.0, 19.6, 19.0, 18.6]
SPX = [7297, 7240, 7190, 7205, 7260, 7290, 7340, 7390, 7440, 7480, 7495]
SPX_L = [7280, 7220, 7160, 7170, 7210, 7260, 7300, 7350, 7400, 7450, 7470]
SPX_H = [7310, 7260, 7215, 7230, 7280, 7310, 7360, 7410, 7460, 7505, 7510]
QQQ = [654.4, 648.0, 640.0, 636.0, 642.0, 646.0, 650.0, 653.0, 656.0, 658.0, 659.0]
QQQ_L = [650, 646, 637, 631, 634, 642, 646, 650, 653, 655, 657]
QQQ_H = [656, 652, 646, 642, 644, 648, 652, 655, 658, 659, 660]


def bars(sym):
    c, h, l = {"VIX": (VIX, VIX_H, VIX), "SPX": (SPX, SPX_H, SPX_L), "QQQ": (QQQ, QQQ_H, QQQ_L),
               "SPY": ([x / 10.7 for x in SPX], [x / 10.7 for x in SPX_H], [x / 10.7 for x in SPX_L])}[sym]
    return [B(d, (c[i - 1] if i else c[0]), h[i], min(l[i], c[i]), c[i]) for i, d in enumerate(DAYS)]


def setup(tmp):
    d = tmp / "scenarios"
    d.mkdir()
    shutil.copyfile(EX, d / EX.name)


def test_path_plays_out_checks_and_plays(tmp_path, monkeypatch):
    monkeypatch.setenv("GD_CAPITAL", "2000")
    monkeypatch.setenv("GD_MAX_POSITION_PCT", "100")
    setup(tmp_path)
    r = scenario.evaluate_all(tmp_path, "2026-12-18", bars)[0]
    met = {c["id"]: c["met"] for c in r["checks"]}
    assert met["vix_25"] == "2026-12-08" and met["spx_near_7150"] == "2026-12-08" and met["qqq_below_649"] == "2026-12-07"
    assert met["qqq_near_630"] == "2026-12-09" and met["qqq_633"] == "2026-12-09"
    assert met["vix_back_below_25"] == "2026-12-09" and met["spx_holds_7150"] == "2026-12-09"
    assert met["vix_20"] == "2026-12-15" and met["spx_7500"] == "2026-12-17" and met["qqq_660"] == "2026-12-16"
    assert met["spx_pin_7500"] is None and r["status"] == "playing out" and (r["met"], r["total"]) == (10, 12)
    assert not any(b["met"] for b in r["breaks"])
    plays = {p["id"]: p["outcome"] for p in r["plays"]}
    assert plays["dip_qqq_put"]["state"] == "time stop" and plays["dip_qqq_put"]["exit"] == 646     # low 631 never hit 630
    assert plays["turn_qqq_call"]["state"] == "target" and plays["turn_qqq_call"]["entry"] == 636
    assert plays["turn_xsp_call"]["state"] == "target" and plays["turn_xsp_call"]["exit_date"] == "2026-12-17"
    assert plays["turn_xsp_call"]["entry"] == 7205                    # the Dec 10 open (the Dec 9 close)
    spy = next(p for p in r["plays"] if p["id"] == "turn_spy_shares")
    assert "up to $2,000 (100% of $2,000)" in spy["sizing"] and "shares at" in spy["sizing"]
    call = next(p for p in r["plays"] if p["id"] == "turn_xsp_call")
    assert "options SPX --side long --entry 7180 --stop 7085 --target 7500 --hold 6 --dry" in call["sizing"]
    assert "expiry: Fri 15 Jan 2027 monthly (after the 18 Dec King" in call["sizing"]
    t = "\n".join(scenario.text([r]))
    assert "[x] VIX reaches 25 (intraday): high 25.40 on 2026-12-08" in t and "play Turn: XSP call: TARGET" in t


def test_waiting_and_broken(tmp_path):
    setup(tmp_path)
    r = scenario.evaluate_all(tmp_path, "2026-12-04", bars)[0]
    assert r["status"] == "watching" and r["met"] == 0
    assert next(c for c in r["checks"] if c["id"] == "vix_back_below_25")["detail"] == "waits for: VIX reaches 25 (intraday)"
    assert all(p["outcome"]["state"] == "waiting" for p in r["plays"])
    crash = lambda s: [B(d, 0, 30, 20, 27) for d in DAYS] if s == "VIX" else bars(s)
    r = scenario.evaluate_all(tmp_path, "2026-12-09", crash)[0]
    assert r["status"] == "broken" and any(b["met"] for b in r["breaks"])
    assert next(p for p in r["plays"] if p["id"] == "turn_xsp_call")["outcome"]["state"] == "off"


def test_map_check(tmp_path):
    setup(tmp_path)
    d = tmp_path / "maps" / "QQQ"
    d.mkdir(parents=True)
    log = {"symbol": "QQQ", "session": "2026-12-07", "cells": [
        {"kind": "GEX", "strike": 660, "expiry": "2026-12-18", "value_k": 120000},
        {"kind": "GEX", "strike": 660, "expiry": "2026-12-07", "value_k": 50000}]}      # expiring that day: left out
    (d / "2026-12-07.json").write_text(json.dumps(log))
    r = scenario.evaluate_all(tmp_path, "2026-12-08", bars)[0]
    c = next(c for c in r["checks"] if c["id"] == "qqq_king_660")
    assert c["met"] == "2026-12-07" and "+120.0M on the 2026-12-07 map" in c["detail"]


def test_report_section_and_cli(tmp_path):
    from gemini_tradingagents import report
    setup(tmp_path)
    r = scenario.evaluate_all(tmp_path, "2026-12-18", bars)
    h = scenario.html(r, report.esc, report.fd)
    assert scenario.evaluate_all(tmp_path, "2026-12-21", bars)[0]["status"] == "expired"
    assert "Dip then pin" in h and "✓" in h and "Stop (index close)" in h and "SPX close below 7,085" in h
    assert scenario.install_examples(tmp_path / "x") == sorted([EX.name, "edge-triggers-2026-12.json"]) and scenario.install_examples(tmp_path / "x") == []
    assert scenario.install_examples(tmp_path / "x", force=True) == sorted([EX.name, "edge-triggers-2026-12.json"])


def test_levels_sizing_across_the_desk(monkeypatch):
    from gemini_tradingagents import cashsim, desk, optrade, rules
    monkeypatch.setenv("GD_SIZING", "levels")
    monkeypatch.setenv("GD_MAX_POSITION_PCT", "100")
    s = desk.sizing({"entry": 100, "stop": 95, "target": 110}, {"atr14": 2, "last_close": 100}, 2000)
    assert round(s["quantity"], 6) == 20 and s["position_pct_capital"] == 100 and s["risk_usd"] == 100
    lim = optrade.limits(capital=2000, mode="cash")
    assert lim["budget"] == 2000 and "levels sizing" in lim["budget_desc"]
    monkeypatch.setenv("GD_SIZING", "risk")
    monkeypatch.setenv("GD_MAX_RISK_PCT", "1.5")
    s = desk.sizing({"entry": 100, "stop": 95, "target": 110}, {"atr14": 2, "last_close": 100}, 2000)
    assert s["risk_usd"] == 30 and s["quantity"] == 6
    assert rules.levels_sizing({"sizing": "levels"}) and not rules.levels_sizing({"sizing": "risk"})


def test_cli_knows_the_scenario_command(tmp_path, monkeypatch, capsys):
    from gemini_tradingagents import cli, scenario as sc
    monkeypatch.setattr(sc, "evaluate_all", lambda out, asof, fn, capital=None: [])
    assert cli.main(["--out", str(tmp_path), "scenario", "--init"]) == 0
    out = capsys.readouterr().out
    assert "Copied into" in out and (tmp_path / "scenarios" / EX.name).exists()


EDGE = Path(scenario.__file__).parent / "scenarios" / "edge-triggers-2026-12.json"
NVDA = [138.8, 136.0, 134.0, 131.0, 128.0, 124.5, 126.0, 127.0, 128.0, 129.0, 130.0]
GOOGL = [285.4, 283.0, 279.0, 276.0, 272.0, 268.0, 270.0, 272.0, 274.0, 276.0, 278.0]


def edge_bars(sym):
    c = {"NVDA": NVDA, "GOOGL": GOOGL, "SPX": SPX, "VIX": VIX}[sym]
    return [B(d, (c[i - 1] if i else c[0]), max(c[i], c[i - 1] if i else c[0]), min(c[i], c[i - 1] if i else c[0]), c[i])
            for i, d in enumerate(DAYS)]


def edge_setup(tmp, edit=None):
    d = tmp / "scenarios"
    d.mkdir()
    s = json.loads(EDGE.read_text())
    if edit:
        edit(s)
    (d / EDGE.name).write_text(json.dumps(s))


def test_edge_triggers_group_takes_the_first_dip_play(tmp_path, monkeypatch):
    monkeypatch.setenv("GD_CAPITAL", "2000")
    monkeypatch.setenv("GD_MAX_POSITION_PCT", "100")
    edge_setup(tmp_path)
    r = scenario.evaluate_all(tmp_path, "2026-12-18", edge_bars)[0]
    met = {c["id"]: c["met"] for c in r["checks"]}
    assert met["nvda_below_135"] == "2026-12-08" and met["googl_below_280"] == "2026-12-08"
    assert met["googl_above_300"] is None and "spx_above_7350" not in met
    plays = {p["id"]: p for p in r["plays"]}
    assert set(plays) == {"dip_googl_put", "dip_nvda_put", "pin_googl_call"}
    assert plays["dip_googl_put"]["outcome"]["state"] == "time stop"    # low 268 never reached 260; same-day tie: GOOGL first
    assert plays["dip_nvda_put"]["outcome"]["state"] == "skipped"
    assert "taken by Dip: GOOGL put" in plays["dip_nvda_put"]["outcome"]["detail"]
    assert plays["pin_googl_call"]["outcome"]["state"] == "waiting"
    s = plays["dip_googl_put"]["sizing"]
    assert s.startswith("one 280 (275 if the premium is over budget) put if its premium fits $2,000") and "spreads" not in s
    assert "expiry: Fri 15 Jan 2027" in s and "--target 260" in s
    assert "one 130 put" in plays["dip_nvda_put"]["sizing"] and "--target 120" in plays["dip_nvda_put"]["sizing"]


def test_exit_if_stops_a_play_on_another_symbols_close(tmp_path, monkeypatch):
    monkeypatch.setenv("GD_CAPITAL", "2000")
    monkeypatch.setenv("GD_MAX_POSITION_PCT", "100")

    def edit(s):                    # target out of reach, so the VIX close below 20 on Dec 15 ends the NVDA put
        s["plays"] = [p for p in s["plays"] if p["id"] == "dip_nvda_put"]
        s["plays"][0]["target"] = 100
    edge_setup(tmp_path, edit)
    r = scenario.evaluate_all(tmp_path, "2026-12-18", edge_bars)[0]
    o = next(p for p in r["plays"] if p["id"] == "dip_nvda_put")["outcome"]
    assert o["state"] == "stopped" and o["exit_date"] == "2026-12-15" and "VIX closed 19.70" in o["detail"]
