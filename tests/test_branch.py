"""Market branch from the VIX map: lines, confirmation, probes, calendar and what each branch arms."""
import json
from datetime import date

from gemini_tradingagents import branch, gexmap, market, report
from tests.test_vix import vix_log

B = lambda d, c, h=None, l=None: [d, c, h if h is not None else c, l if l is not None else c, c, 0]


def test_lines_from_the_dec4_map():
    v = market.vix_read(vix_log())
    assert branch.lines(v) == (20, 25)          # pivot 20 below the VIX; the nearest -GEX above is 25 (brake 26)


def test_confirmation_dead_zone_and_two_closes():
    seq = [B("d0", 21.67), B("d1", 19.8), B("d2", 19.9), B("d3", 20.3), B("d4", 20.7)]
    h = branch.classify(seq, 20, 25, dead=0.5, confirm=2)
    assert [s for _, s in h] == ["chop", "chop", "calm", "calm", "chop"]     # 19.8 alone is on the line; 2 closes confirm
    assert [s for _, s in branch.classify([B("a", 21), B("b", 25.6)], 20, 25, 0.5, 2)] == ["chop", "stress"]
    assert [s for _, s in branch.classify([B("a", 21), B("b", 24.9), B("c", 25.2)], 20, 25, 0.5, 2)] == ["chop", "chop", "chop"]


def test_probe_and_on_the_line_notes():
    n = branch.notes(B("d", 20.3, 21.0, 19.6), "chop", 20, 25, dead=0.5)
    assert any(x.startswith("probe: the low 19.60 went below the calm-down line 20") for x in n)
    assert any(x.startswith("on the line: the close 20.30") for x in n)
    assert branch.notes(B("d", 22.0, 26.0, 21.0), "chop", 20, 25)[0].startswith("probe: the high 26.00 went above the stress line 25")


def test_state_record_and_text(tmp_path):
    d = tmp_path / "maps" / "VIX"
    d.mkdir(parents=True)
    (d / "2026-12-04.json").write_text(json.dumps(vix_log()), encoding="utf-8")
    bars = [B("2026-12-03", 18.5), B("2026-12-04", 21.67), B("2026-12-07", 20.2, 20.9, 19.7)]
    b = branch.state(tmp_path, "2026-12-07", lambda s: bars)
    assert b["branch"] == "chop" and b["days"] == 2 and b["since"] == "2026-12-04" and b["close"] == 20.2
    assert any(x.startswith("probe") for x in b["notes"]) and len(b["bars"]) == 3
    t = "\n".join(branch.text(b))
    assert "Branch: CHOP (day 2, since 2026-12-04) · VIX close 20.20" in t and "calm-down line 20 · stress line 25 · brake 26" in t
    branch.record(tmp_path, b)
    branch.record(tmp_path, b)
    rows = (tmp_path / "branch.csv").read_text().splitlines()
    assert len(rows) == 2 and rows[1].startswith("2026-12-07,20.20,chop,20,25,2026-12-04")
    assert branch.state(tmp_path, "2026-12-30", lambda s: bars) is None           # map older than 7 days


def test_calendar_expiries_and_your_events(tmp_path):
    (tmp_path / "events.txt").write_text("# comment\n2026-12-09 Fed decision (2pm ET)\nbad line\n")
    cal = dict(branch.calendar(tmp_path, "2026-12-04", {"main_expiry": "2026-12-16"}))
    assert cal[date(2026, 12, 9)] == ["Fed decision (2pm ET)"] and cal[date(2026, 12, 11)] == ["weekly expiry"]
    assert cal[date(2026, 12, 16)] == ["VIX expiry"] and cal[date(2026, 12, 18)] == ["monthly expiry"]
    assert date(2026, 12, 4) not in cal


G = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}
SPX = [G(7400, "2026-12-18", -21000), G(7500, "2026-12-18", 15300), G(7150, "2026-12-18", 8900), G(7350, "2026-12-18", -12600),
       G(7450, "2026-12-18", -4700)]


def test_armed_lists_and_report_card(tmp_path):
    f = gexmap.features(SPX, 7297.07, "2026-12-04", 130.61, hold_days=10, window_pct=7.6)
    for sym, log in (("SPX", {"symbol": "SPX", "session": "2026-12-04", "spot": 7297.07, "atr": 130.61, "cells": SPX,
                              "features": f, "vol_state": "spike", "use": True}), ("VIX", vix_log())):
        (tmp_path / "maps" / sym).mkdir(parents=True)
        (tmp_path / "maps" / sym / "2026-12-04.json").write_text(json.dumps(log), encoding="utf-8")
    (tmp_path / "watch").mkdir()
    (tmp_path / "watch" / "AAPL.json").write_text(json.dumps({"symbol": "AAPL", "revisit_if": [
        {"kind": "close_above", "level": 351.17}, {"kind": "signal", "strategy": 2}, {"kind": "close_below", "level": 343.65}]}))
    a = branch.armed(tmp_path, "2026-12-04")
    assert "SPX close above 7,350 → 7,500" in a["calm"] and "AAPL close above 351.17" in a["calm"]
    assert "SPX swings between 7,150 and 7,350 (short gamma)" in a["chop"]
    assert any(x.startswith("SPX close below 7,150 →") for x in a["stress"]) and "AAPL close below 343.65" in a["stress"]
    assert any("exhaustion watch: the VIX reaches 26 and closes back below 25" in x for x in a["stress"])
    b = branch.state(tmp_path, "2026-12-04", lambda s: [B("2026-12-03", 18.5), B("2026-12-04", 21.67)])
    h = report.branch_html(b, branch.calendar(tmp_path, "2026-12-04", b), a)
    assert "Chop" in h and "calm-down line 20" in h and "<svg" in h and "What each branch arms" in h and "Fri 18 Dec" in h
    assert "No market branch" in report.branch_html(None, [], {})
