"""Phase 1b: map features computed in Python from the copied cells."""
from gemini_tradingagents import gexmap, options_map

FRONT, MID, BACK = "2026-12-04", "2026-12-18", "2027-01-15"      # 3, 17 and 45 days after the 2026-12-01 session


def cells():
    g = [(94, MID, 200), (96, FRONT, 600), (96, MID, 400), (98, MID, -500), (99, MID, 50), (100, MID, 30), (101, MID, 20),
         (102, MID, 40), (103, MID, -1000), (104, MID, 1200), (110, BACK, 3000), (96, "2027-06-18", 99999)]   # last: beyond 90d
    v = [(96, MID, 400), (98, MID, -400), (110, BACK, 100)]
    return ([{"kind": "GEX", "strike": k, "expiry": e, "value_k": x} for k, e, x in g]
            + [{"kind": "VEX", "strike": k, "expiry": e, "value_k": x} for k, e, x in v])


def test_features_on_a_built_map():
    f = gexmap.features(cells(), 100.0, "2026-12-01", 2.0, hold_days=10)
    assert f["zone"] == [93.68, 106.32] and f["layers"] == {"front": [FRONT], "middle": [MID], "back": [BACK]}
    k = f["king"]
    assert (k["strike"], k["sign"], k["expiry"], k["in_zone"]) == (110, "+", BACK, False)      # beyond-90d cell ignored
    assert f["thresholds_k"] == {"significant": 990.0, "pocket": 300.0}
    assert f["configuration"]["label"] == "+GEX below / -GEX above"                            # 96 below, 103 above
    assert (f["floor"], f["ceiling"]) == (96, 104)
    assert f["alignment"]["near"]["label"] == "-GEX / -VEX"                                    # 98..102 band: -360K, VEX -400K
    assert [g["strike"] for g in f["gatekeepers"]] == [103, 104]
    assert f["air_pockets"] == [{"from": 99, "to": 102, "side": "around"}]
    assert [p["strike"] for p in f["pin_zones"]] == [96] and f["pin_zones"][0]["expiry"] == FRONT
    flips = {tuple(p["between"]): p["joint_vex_flip"] for p in f["polarity_levels"]}
    assert flips == {(96, 98): True, (103, 104): False}
    assert f["stacked_nodes"] == [{"lower": 103, "upper": 104, "type": "rug (+GEX over -GEX)", "inner": 103}]
    assert [d["strike"] for d in f["dormant"]] == [110]
    t = gexmap.text(f)
    for s in ("King: 110 (+GEX", "DORMANT", "+GEX below / -GEX above", "Floor (largest +GEX below, in zone): 96 ",
              "99-102 (around)", "96/98 (+ below, - above, JOINT with VEX)", "103/104 rug (+GEX over -GEX), trigger 103",
              "Pin zones (+GEX and +VEX): 96 (into 2026-12-04)"):
        assert s in t, s


def test_no_features_without_inputs():
    assert gexmap.features([], 100, "2026-12-01", 2) is None
    assert gexmap.features(cells(), 100, "2026-12-01", None) is None
    only_vex = [c for c in cells() if c["kind"] == "VEX"]
    assert gexmap.features(only_vex, 100, "2026-12-01", 2) is None


def test_real_aapl_map_reads_sensibly():
    from tests.test_options_map import SKYLIT
    f = gexmap.features(SKYLIT["cells"], 358.54, "2026-11-27", 6.5)
    assert f["king"]["strike"] == 350 and f["king"]["sign"] == "+" and f["ceiling"] == 365
    assert {p["strike"] for p in f["pin_zones"]} >= {365} and f["layers"]["back"] == []


def test_reader_never_reads_sign_from_colour():
    assert "never infer it from the cell's colour" in options_map.READ


def test_features_reach_the_prompt_text():
    from tests.test_options_map import SKYLIT, MON_SGT_0117
    r = options_map.check(dict(SKYLIT), "AAPL", 358.54, now=MON_SGT_0117, last_bar_date="2026-11-27")
    r["features"] = gexmap.features(r["cells"], 358.54, r["session"], 6.5)
    txt = options_map.as_text(r)
    assert "MAP FEATURES (Python" in txt and "King: 350" in txt
    r["features"] = {"broken": True}
    assert "map features not shown" in options_map.as_text(r)                               # never crashes the run


def test_desk_run_computes_features(monkeypatch, tmp_path):
    from tests.test_desk import _patch, _tmp
    from tests.test_options_map import MapLLM, SKYLIT, _png
    from gemini_tradingagents import desk
    _patch(monkeypatch, {})
    read = {"map": SKYLIT["maps"][0], "cells": [c for c in SKYLIT["cells"] if c["kind"] == "GEX"],
            "gamma_regime": "unclear", "read_confidence": "high"}
    llm = MapLLM(read, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path)], "notes": [], "as_of": None})
    assert r["options_map"]["features"]["king"]["strike"] is not None
    assert "MAP FEATURES (Python" in r["options_stage"]["output"]
