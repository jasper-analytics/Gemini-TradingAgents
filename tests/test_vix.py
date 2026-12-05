import json

from gemini_tradingagents import market, options_map, watch

# the Dec 4 VIX map (Skylit, read by hand): Dec 16 expiry mostly
CELLS = [(20, "2026-12-16", -41092.8), (20, "2027-01-20", -1711.0), (20, "2027-02-17", -1020.3), (20, "2027-03-17", -1768.8),
         (18, "2026-12-16", 16661.5), (18, "2027-01-20", -1296.0), (25, "2026-12-16", -9836.1), (25, "2027-01-20", 1344.1),
         (26, "2026-12-16", 6927.7), (26, "2027-01-20", 1194.2), (29, "2026-12-16", -6546.2), (21, "2026-12-16", -5684.2),
         (19, "2027-01-20", -3747.1), (22, "2027-02-17", 3966.1), (28, "2027-02-17", 2174.6), (16, "2027-01-20", 2368.3)]


def vix_log(session="2026-12-04", spot=21.67):
    return {"symbol": "VIX", "session": session, "use": True, "spot": spot, "features": {"spot": spot, "atr": 2.0},
            "cells": [{"kind": "GEX", "strike": k, "expiry": e, "value_k": v} for k, e, v in CELLS]}


def test_vix_read_the_vix_way():
    v = market.vix_read(vix_log())
    assert v["pivot"] == 20 and v["pivot_k"] < -45000 and v["settle"] == 18 and v["brake"] == 26
    assert v["acc_above"] == [25, 29] and v["acc_below"] == [21] and v["main_expiry"] == "2026-12-16"   # 21 < 21.67
    t = market.vix_text(v)
    assert "pivot 20 (-GEX: a move through it accelerates)" in t
    assert "calm-down path: a VIX close below 20 tends to run toward 18" in t
    assert "stress path: a VIX rise through 25 tends to stall at 26" in t


def test_window_backdrop_watch_and_mapscore(tmp_path):
    assert options_map.window_for("VIX", 21.67, 2.0) == 60 and options_map.window_for("SPX", 7300, 95) <= 10
    d = tmp_path / "maps" / "VIX"
    d.mkdir(parents=True)
    (d / "2026-12-04.json").write_text(json.dumps(vix_log()), encoding="utf-8")
    b = market.backdrop(tmp_path, "2026-12-07")
    assert b["vix"]["pivot"] == 20 and "VIX (2026-12-04, 21.67)" in market.text(b)
    bars = [["2026-12-04", 0, 0, 0, 21.67, 0], ["2026-12-07", 0, 0, 0, 19.4, 0]]
    txt = "\n".join(watch.index_section(tmp_path, lambda s: bars, today="2026-12-08"))
    assert "VIX: close 19.40 on 2026-12-07 · pivot 20 (-GEX) · settle 18 · next above 25" in txt
    assert "Branch: CALM-DOWN (day 1, since 2026-12-07)" in txt and (tmp_path / "branch.csv").exists()
    from gemini_tradingagents import mapscore
    assert mapscore.logs(tmp_path) == []
