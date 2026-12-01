"""Path chart, secondary levels, star warning outside the active zone."""
from gemini_tradingagents import gexmap, options_map, paths
from tests.test_phase1d import bars_seq

G = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}
CELLS = [G(101, "2026-12-18", 9000), G(98, "2026-12-02", 400), G(96, "2026-12-18", -600), G(104, "2026-12-18", 500),
         G(106, "2026-12-18", -450), {"kind": "VEX", "strike": 101, "expiry": "2026-12-18", "value_k": 800}]


def feats():
    return gexmap.features(CELLS, 100.0, "2026-11-30", 2.0, hold_days=10)


def test_secondary_levels_when_the_king_dominates():
    f = feats()
    assert f["king"]["strike"] == 101
    assert [x["strike"] for x in f["secondary"]] == [96, 98, 104, 106]      # 33% of the next largest (600K) = 198K
    assert "Secondary levels (the King dominates" in gexmap.text(f)
    even = gexmap.features([G(101, "2026-12-18", 900), G(96, "2026-12-18", -600)], 100.0, "2026-11-30", 2.0, hold_days=10)
    assert even["secondary"] == []


def test_scenarios_base_up_down():
    regime, sc = paths.scenarios(feats(), CELLS, "falling")
    by = {s["name"]: s for s in sc}
    assert regime == "long gamma"
    assert by["Base"]["target"] == 101 and "into 2026-12-18" in by["Base"]["why"] and by["Base"]["days"] == 14
    assert by["Up"]["trigger"] == "daily close above 101" or by["Up"]["trigger"] == "daily close above 104"
    assert by["Down"]["trigger"].startswith("daily close below 98") and by["Down"]["target"] == 96
    assert by["Down"]["days"] == 4                                          # (4 / 2)^2


def test_page_renders_with_emas_paths_and_confluence(tmp_path):
    bars = [list(b) for b in bars_seq([(100, 101)] * 220)]
    out = paths.write(tmp_path / "x-paths.html", "TEST", bars, feats(), CELLS, "falling")
    page = (tmp_path / "x-paths.html").read_text()
    assert out and page.startswith("<!DOCTYPE html>") and "<svg" in page and "EMA20" in page and "EMA200" in page
    assert "Base 101" in page and "Paths (conditions, not forecasts)" in page and "EMA confluence: EMA20 101.00 sits on 101 (King)" in page


def test_star_outside_the_active_zone_is_not_warned(tmp_path, monkeypatch):
    import json
    monkeypatch.delenv("GD_GEX_WINDOW_PCT", raising=False)
    img = tmp_path / "a.png"
    img.write_bytes(b"x")

    class L:
        def ask(self, *a, **k):
            return json.dumps({"maps": [{"kind": "VEX", "ticker": "AAPL", "as_of": None,
                                         "starred": {"strike": 400, "expiry": "2027-02-19", "value_k": -824376.6}}],
                               "cells": [{"kind": "VEX", "strike": 350, "expiry": "2026-12-18", "value_k": 500},
                                         {"kind": "GEX", "strike": 350, "expiry": "2026-12-18", "value_k": 900}],
                               "gamma_regime": "positive", "read_confidence": "high"})
    r, _ = options_map.read(L(), "AAPL", 354.0, [str(img)], as_of="2026-11-30 16:00 ET", last_bar_date="2026-11-30", atr=8.17)
    assert not any("outside the copied range" in w for w in r["warnings"])
