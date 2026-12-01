"""The daily HTML report."""
import json

from gemini_tradingagents import gexmap, maps, report
from tests.test_phase1d import bars_seq

G = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}
DAY1 = [G(101, "2026-12-18", 9000), G(98, "2026-12-02", 400), G(98, "2026-12-18", 300), G(96, "2026-12-18", -600),
        G(104, "2026-12-18", 500)]
DAY2 = [G(101, "2026-12-18", 9500), G(98, "2026-12-18", 700), G(96, "2026-12-18", -200), G(104, "2026-12-18", 500),
        G(103, "2026-12-18", -900)]

RUN_MD = """# AAPL · gemini-tradingagents

## Final verdict: **NO-GO**
Judge (gemini-4-carbon, google-adk LlmAgent): **NO-GO**, no trade
- Latest walk-forward window lost money.
- Only 0.67R to the 365 ceiling.

Thesis: something
Key risks: Gamma cliff after Dec 4.; Vol re-expansion.
Proven wrong if: close below SMA50 343.83.

## Revisit if (checked daily by `gemini-tradingagents watch`, free)
- daily close below 350.0: improves reward:risk
"""


def log(sym, session, cells):
    f = gexmap.features(cells, 100.0, session, 2.0, hold_days=10)
    return {"symbol": sym, "session": session, "spot": 100.0, "atr": 2.0, "cells": cells, "features": f, "vol_state": "falling"}


def setup(tmp):
    d = maps.map_dir(tmp, "AAPL")
    d.mkdir(parents=True)
    (d / "2026-11-23.json").write_text(json.dumps(log("AAPL", "2026-11-23", DAY1)))
    (d / "2026-11-30.json").write_text(json.dumps(log("AAPL", "2026-11-30", DAY1)))
    (tmp / "AAPL-20261201-1110.md").write_text(RUN_MD)
    (tmp / "AAPL-20261201-1057-agents.md").write_text("agents")
    return log("AAPL", "2026-12-02", DAY2)


def test_level_changes_vs_previous_and_week(tmp_path):
    cur = setup(tmp_path)
    prev = maps.previous(tmp_path, "AAPL", "2026-12-02")
    week = report.week_ago(tmp_path, "AAPL", "2026-12-02")
    assert prev["session"] == "2026-11-30" and week["session"] == "2026-11-23"
    rows = {r["strike"]: r for r in report.level_changes(cur, prev, week)}
    assert rows[98]["prev"] == 300 and rows[98]["tag_prev"] == "NEW"      # Dec 2 expired by the Dec 2 close: left out
    assert rows[96]["tag_prev"] == "FADED" and rows[103]["tag_prev"] == "NEW"
    assert rows[101]["king"] and rows[101]["expiry"] == "2026-12-18"


def test_last_full_run_digest(tmp_path):
    setup(tmp_path)
    r = report.last_full_run(tmp_path, "AAPL", "2026-12-02")
    assert r["verdict"] == "NO-GO" and r["reasons"][0].startswith("Latest walk-forward") and "Gamma cliff" in r["risks"]
    assert r["wrong_if"].startswith("close below SMA50") and r["revisit"][0].startswith("daily close below 350")
    assert r["agents"] == "AAPL-20261201-1057-agents.md"
    assert report.last_full_run(tmp_path, "AAPL", "2026-12-20") is None                  # older than 7 days


def test_report_page_has_tabs_overview_and_watch(tmp_path):
    cur = setup(tmp_path)
    bars = [list(b) for b in bars_seq([(99, 100)] * 220)]
    infos = {"AAPL": {"cur": cur, "bars": bars, "summary": {"regime": "long gamma"}, "warnings": [], "changes": [],
                      "expiry_week": [], "use": True}}
    wtxt = ("Watch · x\n\nAAPL: close 100 on 2026-12-02\n  PLAYBOOK B: a low tapped the floor 98 and closed above it\n"
            "  -> full run: suggested\n\nTemplate A (pit reversal) forward test: no signal today")
    p = report.write(tmp_path, "2026-12-02", infos, wtxt, None, ["MSFT (screenshot not updated)"])
    page = open(p).read()
    assert p.endswith("daily/2026-12-02.html") and "id='p-Overview'" in page and "id='p-AAPL'" in page
    assert "Last full run 2026-12-01: NO-GO" in page and "Proven wrong if" in page and "PLAYBOOK B" in page
    assert "FADED" in page and "Not read today: MSFT" in page and "Pit-reversal forward test" in page


def test_rebuild_from_logs_without_reading(tmp_path):
    from gemini_tradingagents import maps
    cur = setup(tmp_path)
    (maps.map_dir(tmp_path, "AAPL") / "2026-12-02.json").write_text(json.dumps(cur))
    bars = [list(b) for b in bars_seq([(99, 100)] * 220)]
    msg = maps.rebuild("2026-12-02", tmp_path, bars_fn=lambda s: bars, watch_fn=lambda d: "WATCH")
    assert "Report rebuilt from 1 logged map(s), no model calls" in msg
    page = (tmp_path / "daily" / "2026-12-02.html").read_text()
    assert "id='p-AAPL'" in page and "No new map today" not in page and "font-size:13px" in page
    assert "no logged maps" in maps.rebuild("2026-01-01", tmp_path, bars_fn=lambda s: bars, watch_fn=lambda d: "").lower()
