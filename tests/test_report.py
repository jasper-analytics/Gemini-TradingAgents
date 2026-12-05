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
    assert "Last full run: Tue 1 Dec, <b>NO-GO</b>" in page and "Proven wrong if" in page and "PLAYBOOK B" in page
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


# ---- patch 0072: the positioning brief ---------------------------------------------------------------------------

def test_internal_names_cleaned_and_first_sentence():
    t = "Vibe-Trading (gemini-3.8-flash) shows both strategies lost money. More detail follows here."
    assert report.clean(t).startswith("The backtest shows") and "gemini" not in report.clean(t)
    assert report.clean("In Vibe-Trading (gemini-3.8-flash) engine files, the stronger strategy") .startswith("In the backtest, the")
    assert report.clean("exceeding the HARD RULES limit") == "Exceeding the desk's rules limit"
    a, b = report.split_first("First part here. Second part. Third.")
    assert a == "First part here." and b == "Second part. Third."


def test_number_and_date_formats():
    assert report.fk(7150.0) == "7,150" and report.fk(352.5) == "352.5" and report.fp(7297.07) == "7,297.07"
    assert report.fd("2026-12-04") == "Fri 4 Dec" and report.fd("2026-12-04", True) == "Fri 4 Dec 2026"


def test_magnets_in_expiry_order_within_two_atr():
    G2 = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}
    f = {"spot": 345.87, "atr": 7.52, "session": "2026-12-04",
         "king": {"strike": 340, "sign": "+", "expiry": "2026-12-18"},
         "pin_zones": [{"strike": 347.5, "expiry": "2026-12-07"}, {"strike": 367.5, "expiry": "2026-12-07"},
                       {"strike": 352.5, "expiry": "2026-12-11"}, {"strike": 345, "expiry": "2026-12-04"}]}
    assert report.magnet_text(f) == "347.5 into Mon 7 Dec → 352.5 into Fri 11 Dec → 340 into Fri 18 Dec"


def test_old_map_drops_expired_levels_and_gets_no_tab(tmp_path):
    cur = setup(tmp_path)                             # AAPL maps of Nov 23 and Nov 30; DAY1 has a Dec 2 strike
    bars = [list(b) for b in bars_seq([(99, 100)] * 220)]
    infos = maps.infos_from_logs(tmp_path, "2026-12-03", bars_fn=lambda s: bars)
    a = infos["AAPL"]
    assert a["stale"] and a["expired"] == 4 and all(str(c["expiry"]) > "2026-12-03" for c in a["cur"]["cells"])
    assert a["last_close"] is not None
    p = report.write(tmp_path, "2026-12-03", infos, "", None)
    page = open(p).read()
    assert "Not mapped since" in page and "id='p-AAPL'" not in page and "Mon 30 Nov" in page
    import os
    os.environ["GD_REPORT_STALE_TABS"] = "1"
    try:
        page = open(report.write(tmp_path, "2026-12-03", infos, "", None)).read()
        assert "id='p-AAPL'" in page and "levels from options that have expired since are left out" in page
    finally:
        del os.environ["GD_REPORT_STALE_TABS"]


def test_brief_layout_header_quality_footer_and_print(tmp_path):
    cur = setup(tmp_path)
    cur["as_of"] = "2026-12-02T16:00-05:00"
    cur["warnings"] = ["qqq-gex.webp: highlighted big node(s) about +46 points from spot did not fit and were cropped out",
                       "image 1: read as 5 band images of up to 12 strikes"]
    bars = [list(b) for b in bars_seq([(99, 100)] * 220)]
    infos = {"AAPL": {"cur": cur, "bars": bars, "summary": {"regime": "long gamma"}, "warnings": cur["warnings"],
                      "changes": ["floor moved: 98.0 -> 101.0"], "expiry_week": [], "use": True}}
    page = open(report.write(tmp_path, "2026-12-02", infos, "", None)).read()
    assert "Positioning brief · Wed 2 Dec 2026" in page and "maps at the 16:00 ET close" in page
    assert "check AAPL (see its tab)" in page and "Glossary" in page and "beforeprint" in page and "@media print" in page
    assert "did not fit and were cropped out</p>" in page and "Read notes (1)" in page       # important shown, rest folded
    assert "floor 98 → 101" in page and "Technical read" in page and "prefers-color-scheme:dark" in page
    assert "vs a week" not in page                    # the empty week-earlier columns are hidden


# ---- patch 0073 ---------------------------------------------------------------------------------------------------

def test_old_map_levels_are_measured_from_todays_close():
    G2 = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}
    cells = [G2(500, "2027-01-15", 6100), G2(480, "2026-12-18", 3500), G2(460, "2026-12-18", 2600), G2(450, "2026-12-18", 2800),
             G2(440, "2026-12-18", 1000), G2(520, "2026-12-18", 4100)]
    # MSFT: mapped at 487.20, now 450.00: 480 sits above the price now, so it is no longer the floor
    assert report.stale_levels(cells, 450.0) == (440, 500, 500)     # 500 (+6.1M) is the largest above: King and ceiling
    assert report.stale_levels(cells, 450.0, 445, 530) == (None, 500, 500)       # strikes outside what was read are left out
    assert report.stale_levels([], 450.0) == (None, None, None)


def test_rolled_off_line_merged_warnings_and_separators():
    from gemini_tradingagents import paths
    assert report._moved("rolled off since then: 2026-12-03, 2026-12-04 (179,942K of GEX across strikes)") == \
        "Thu 3 Dec and Fri 4 Dec expiries rolled off (179.9M of GEX)"
    ws = ["qqq-gex.webp: big node(s) did not fit and were cropped out", "qqq-vex.webp: big node(s) did not fit and were cropped out",
          "image 1: read as 5 band images"]
    assert report.merge_pairs(ws) == ["qqq-gex.webp and qqq-vex.webp: big node(s) did not fit and were cropped out",
                                      "image 1: read as 5 band images"]
    assert paths.comma("daily close above 7350 → 6884.04 into 2026-12-18; 352.5") == "daily close above 7,350 → 6,884.04 into 2026-12-18; 352.5"
