"""Phase 1c: the deterministic GEX/VEX read (observe mode)."""
import copy

from gemini_tradingagents import desk, gexmap, playbook
from tests.test_gexmap import cells


def feats():
    return gexmap.features(cells(), 100.0, "2026-12-01", 2.0, hold_days=10)


def vol(state, flags=()):
    return {"vix": {"state": state, "vix": 20.0}, "flags": list(flags)}


def tweak(f, alignment=None, below=None, above=None, floor="keep", vex_below=None, vex_above=None):
    g = copy.deepcopy(f)
    if alignment:
        g["alignment"]["near"]["label"] = alignment
    if below:
        g["configuration"]["below"]["sign"] = below
    if above:
        g["configuration"]["above"]["sign"] = above
    if floor != "keep":
        g["floor"] = floor
    if vex_below or vex_above:
        g["vex"]["middle"] = {"below": vex_below or "flat", "above": vex_above or "flat", "below_k": 0, "above_k": 0}
    return g


DIP = {"source": "strategy 1: Uptrend Pullback Mean-Reversion", "side": "long", "entry": 100.0, "stop": 96.0}
TREND = {"source": "strategy 2: MACD crossover", "side": "long", "entry": 100.0, "stop": 96.0}


def test_strategy_types():
    assert playbook.strategy_type("Uptrend Oversold Pullback") == "dip-buy"
    assert playbook.strategy_type("MACD crossover") == "trend" and playbook.strategy_type("committee") == "other"


def test_built_map_dip_buy_is_against():
    r = playbook.read(feats(), vol("falling"), DIP)
    assert r["fit"].startswith("against (-GEX/-VEX") and r["size_tier"] == "none" and r["playbook"] == "none"
    assert r["next_node"] == 103 and r["reward_r"] == 0.75
    assert any("King 110 is dormant" in w for w in r["warnings"])


def test_shelf_drift_supported():
    f = tweak(feats(), alignment="+GEX / +VEX", floor=99.0)
    r = playbook.read(f, vol("falling"), DIP)
    assert r["fit"] == "supported (+GEX/+VEX, calm)" and r["playbook"] == "B shelf drift"
    assert r["size_tier"] == "reduced (only 0.75R to the next node)"     # supported, but too little room to 103
    assert "daily low taps the floor 99 and closes above it" in r["revisit_if"]


def test_rug_risk_when_vol_rises():
    f = tweak(feats(), alignment="+GEX / +VEX", vex_below="+")
    r = playbook.read(f, vol("rising"), DIP)
    assert any(w.startswith("rug risk") for w in r["warnings"]) and r["fit"].startswith("caution")
    assert "VIX curls down (two closes under its 5-day peak)" in r["revisit_if"]
    assert "RUG RISK" in playbook.vex_read(f, vol("rising"))


def test_panic_bounce_and_pit_reversal():
    f = tweak(feats(), alignment="-GEX / +VEX")
    r = playbook.read(f, vol("curl down"), DIP)
    assert r["playbook"] == "D panic bounce" and r["fit"].startswith("supported (panic-low")
    f2 = tweak(feats(), alignment="+GEX / -VEX", below="-")
    assert playbook.read(f2, vol("curl down"), DIP)["playbook"] == "A pit reversal"


def test_trap_and_chase():
    f = tweak(feats(), alignment="+GEX / +VEX", below="-", above="+")
    r = playbook.read(f, vol("falling"), DIP)
    assert r["fit"] == "against (no dealer support below)" and any(w.startswith("trap configuration") for w in r["warnings"])
    bars = [(f"d{i}", 100, 101, 99, 100, 1e6) for i in range(25)] + [("d25", 100, 106, 100, 105, 1e6)]
    r2 = playbook.read(tweak(feats(), alignment="+GEX / +VEX"), vol("falling"), TREND, bars)
    assert any(w.startswith("chase") for w in r2["warnings"]) and r2["playbook"] != "C polarity pullback"


def test_calendar_warnings_and_no_map():
    v = vol("mixed", ["earnings 2026-12-08 in 5 session(s): IV usually rises", "1 session(s) after monthly expiry 2026-11-20: x"])
    r = playbook.read(None, v, DIP)
    assert r["fit"] == "no map" and len(r["warnings"]) == 2
    assert playbook.structure(None, v) == {"available": False, "vol_state": "mixed"}


def test_phase_labels():
    f = tweak(feats(), alignment="+GEX / +VEX")
    assert playbook.phase(f, vol("falling")).startswith("5") and playbook.phase(f, vol("curl down")).startswith("4")
    assert playbook.phase(tweak(feats(), alignment="-GEX / -VEX"), vol("spike")).startswith("3")


def test_report_has_the_read_and_judge_does_not(monkeypatch, tmp_path):
    from tests.test_desk import _patch, _tmp
    from tests.test_options_map import MapLLM, SKYLIT, _png
    from tests.test_shadow import VIBE_TXT, AMZN_S1, AMZN_S2
    from gemini_tradingagents import stages
    _patch(monkeypatch, {})
    monkeypatch.setattr(stages, "vibe_trading", lambda sym, dry_run=False, deep=False, plan="", iters=None, names=(): {
        "stage": "Vibe-Trading", "status": "ok", "model": "m", "command": "c", "output": VIBE_TXT, "stderr": "",
        "backtests": [AMZN_S1, AMZN_S2]})
    read = {"map": SKYLIT["maps"][0], "cells": [c for c in SKYLIT["cells"] if c["kind"] == "GEX"],
            "gamma_regime": "unclear", "read_confidence": "high"}
    llm = MapLLM(read, {"verdict": "NO-GO", "decision": "no trade", "reasons": ["r"]})
    r = desk.run(llm, "TEST", _tmp(), gex={"paths": [_png(tmp_path)], "notes": [], "as_of": None})
    rep = desk.report_md(r, "")
    assert "## GEX/VEX read (observe mode" in rep and r["gex_read"]["trades"]
    assert all("fit **" not in c[1] and "playbook" not in c[1].lower() for c in llm.calls if c[0] == "judge")


def test_real_aapl_map_no_false_pit_and_no_dip_tags_for_trend():
    from tests.test_options_map import SKYLIT
    f = gexmap.features(SKYLIT["cells"], 358.54, "2026-11-27", 6.5)
    v = vol("curl down")
    c = playbook.read(f, v, {"source": "committee", "side": "long", "entry": 358.54, "stop": 343.0})
    m = playbook.read(f, v, {"source": "strategy 1: MACD crossover", "side": "long", "entry": 358.54, "stop": 345.54})
    assert c["playbook"] == "none"                      # the -GEX at 362.5-365 is above spot: not a pit
    assert m["playbook"] == "none" and not m["size_tier"].startswith("aggressive")
    assert c["next_node"] == 365 and c["reward_r"] == 0.42


def test_shelf_life_front_week_floor_and_tier_caps():
    # floor 98 lives in the front week (+900K) and turns negative after it (-300K); 104 is the later ceiling
    cs = [{"kind": "GEX", "strike": 98, "expiry": "2026-12-02", "value_k": 900}, {"kind": "GEX", "strike": 98, "expiry": "2026-12-18", "value_k": -300},
          {"kind": "GEX", "strike": 96, "expiry": "2026-12-18", "value_k": 400}, {"kind": "GEX", "strike": 104, "expiry": "2026-12-18", "value_k": 500},
          {"kind": "VEX", "strike": 98, "expiry": "2026-12-18", "value_k": 1000}, {"kind": "VEX", "strike": 104, "expiry": "2026-12-18", "value_k": 800}]
    f = gexmap.features(cs, 100.0, "2026-12-01", 2.0, hold_days=10)
    assert f["floor"] == 98 and f["shelf_life"]["floor"] == {"strike": 98, "front_k": 900.0, "after_front_k": -300.0, "expiring": True}
    assert f["floor_after_front"] == 96 and "Shelf life" in gexmap.text(f) and "Floor after the front week: 96" in gexmap.text(f)
    f2 = tweak(f, alignment="+GEX / +VEX")
    r = playbook.read(f2, vol("falling"), {**DIP, "entry": 100.0, "stop": 98.5})
    assert r["playbook"] == "B shelf drift" and "floor_expiring" in r["warning_codes"] and "not_at_shelf" in r["warning_codes"]
    assert r["reward_r"] == 2.67 and r["size_tier"] == "standard"        # room enough, but no aggressive tier on a fading shelf


def test_floor_and_king_at_one_strike_warn_once():
    # AAPL 2026-12-02: 350 was both the floor and the King, and both lived in the front week
    f = feats()
    g = copy.deepcopy(f)
    life = {"strike": 99.0, "front_k": 900.0, "after_front_k": -300.0, "expiring": True}
    g["floor"] = 99.0
    g["shelf_life"] = {"floor": dict(life), "king": dict(life), "ceiling": None}
    r = playbook.read(g, vol("falling"), {**DIP, "stop": 96.0})
    shelf = [w for w in r["warnings"] if "front-week" in w]
    assert len(shelf) == 1 and shelf[0].startswith("floor and King 99 ")
    assert "floor_expiring" in r["warning_codes"] and "king_expiring" in r["warning_codes"]
    line = [x for x in gexmap.text(g).splitlines() if x.startswith("Shelf life")][0]
    assert line.count("99 (") == 1 and "floor and King 99 (900K" in line
