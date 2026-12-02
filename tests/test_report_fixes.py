"""Fixes from the first real report (2026-11-30)."""
import re

from gemini_tradingagents import gexmap, market, paths, playbook, report
from tests.test_phase1d import bars_seq

G = lambda k, e, v: {"kind": "GEX", "strike": k, "expiry": e, "value_k": v}


def test_zone_is_clipped_to_the_strikes_read_and_down_path_says_so():
    # MU-like: ATR 10% of spot, reader window +/-10%
    cells = [G(100, "2026-12-18", 900), G(95, "2026-12-18", 400), G(105, "2026-12-18", -300)]
    f = gexmap.features(cells, 100.0, "2026-11-30", 10.0, hold_days=10, window_pct=10)
    assert f["zone_clipped"] and f["zone"] == [90.0, 110.0]
    assert "clipped to the strikes read, +/-10% of spot" in gexmap.text(f)
    _, sc = paths.scenarios(f, cells, "falling")
    down = next(s for s in sc if s["name"] == "Down")
    assert down["target"] == 90.0 and "edge of the mapped range" in down["why"] and "unknown" in down["why"]


def test_targets_are_positive_levels_at_least_half_an_atr_away():
    # SPX-like: -GEX King just above, -GEX next, +GEX ceiling further up
    cells = [G(7400, "2026-12-18", -16600), G(7450, "2026-12-18", -8100), G(7500, "2026-12-18", 13200),
             G(7150, "2026-12-18", 7600), G(7350, "2026-12-18", -11700)]
    f = gexmap.features(cells, 7344.73, "2026-11-30", 146.37, hold_days=10, window_pct=7.6)
    _, sc = paths.scenarios(f, cells, "curl down")
    up = next(s for s in sc if s["name"] == "Up")
    assert up["trigger"] == "daily close above 7350" or up["trigger"] == "daily close above 7400"
    assert up["target"] == 7500 and "through -GEX" in up["why"]


def test_base_never_targets_a_king_beyond_the_floor():
    # AAPL-like: King 345 below the 350 floor
    cells = [G(345, "2026-12-02", 10131), G(345, "2027-01-15", 5356), G(350, "2026-12-02", 20045), G(350, "2027-01-15", -6091),
             G(365, "2026-12-04", 14500), G(360, "2026-12-02", 8100),
             {"kind": "VEX", "strike": 360, "expiry": "2026-12-18", "value_k": 900}]
    f = gexmap.features(cells, 354.0, "2026-11-30", 8.17, hold_days=10, window_pct=7.3)
    assert f["king"]["strike"] == 345 and f["floor"] == 350
    _, sc = paths.scenarios(f, cells, "curl down")
    base = sc[0]
    assert base["target"] != 345 and base["target"] >= 350


def test_regime_is_one_definition_everywhere():
    cells = [G(150, "2026-12-18", 10), G(140, "2027-01-15", 18100), G(165, "2027-02-19", 17400)]
    f = gexmap.features(cells, 152.55, "2026-11-30", 12.45, hold_days=10, window_pct=10)
    r, _ = paths.scenarios(f, cells, "curl down")
    assert r == gexmap.regime(f) == market.summarize({"symbol": "NVDA", "session": "2026-11-30", "features": f})["regime"]


def test_chart_keeps_price_history_and_labels_do_not_collide():
    bars = [list(b) for b in bars_seq([(900, 920)] * 200 + [(680, 690)] * 30)]
    cells = [G(k, "2026-12-04", (1 if i % 2 else -1) * (300 + 50 * i)) for i, k in enumerate((690, 700, 702.5, 710, 720, 730, 740))]
    f = gexmap.features(cells, 690.0, "2026-11-30", 66.87, hold_days=10, window_pct=10)
    page = paths.page("MU", bars, f, cells, "curl down")
    ys = [float(v) for v in re.findall(r'<text x="83" y="([\d.]+)"', page)]
    assert all(abs(a - b) >= 12 for i, a in enumerate(ys) for b in ys[i + 1:])
    assert re.search(r'<text x="\d+" y="[\d.]+" text-anchor="end" fill="#666">9\d\d', page)   # axis reaches the 920s


def test_expiry_week_folds_levels_of_one_expiry_and_alerts_ignore_none_reached():
    cells = [G(101, "2026-12-02", 900), G(103, "2026-12-02", 700), {"kind": "VEX", "strike": 103, "expiry": "2026-12-02", "value_k": 900}]
    f = gexmap.features(cells, 102.0, "2026-11-30", 2.0, hold_days=10)
    notes = playbook.expiry_week(f)
    assert len(notes) == 1 and "King 101 and pin 103" in notes[0]
    assert report._alerts(["  GEX levels (maps as of x): none reached since the run"]) == []
    assert report._alerts(["  PLAYBOOK B: a low tapped the floor 98"]) != []


def test_full_run_found_in_archive(tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "AAPL-20261201-1110.md").write_text("## Final verdict: **NO-GO**\n")
    r = report.last_full_run(tmp_path, "AAPL", "2026-11-30")
    assert r and r["verdict"] == "NO-GO" and r["file"] == "archive/AAPL-20261201-1110.md"


def test_svg_ids_are_unique_per_chart_and_pin_base_runs_to_its_expiry():
    bars = [list(b) for b in bars_seq([(99, 100)] * 220)]
    cells = [G(101, "2026-12-02", 900), G(98, "2026-12-18", 500), G(104, "2026-12-18", 400),
             {"kind": "VEX", "strike": 101, "expiry": "2026-12-02", "value_k": 900}]
    f = gexmap.features(cells, 100.0, "2026-11-30", 2.0, hold_days=10)
    a, b = paths.body("AAPL", bars, f, cells, "falling"), paths.body("BRK.B", bars, f, cells, "falling")
    assert 'id="plot-AAPL"' in a and 'id="plot-BRKB"' in b and "url(#arrBase-AAPL)" in a and 'id="plot"' not in a
    _, sc = paths.scenarios(f, cells, "falling")
    assert sc[0]["target"] == 101 and sc[0]["days"] == 2


def test_googl_finds_a_goog_full_run(tmp_path):
    (tmp_path / "GOOG-20261130-1510.md").write_text("## Final verdict: **NO-GO**\n")
    assert report.last_full_run(tmp_path, "GOOGL", "2026-11-30")["file"] == "GOOG-20261130-1510.md"


def test_stale_signal_blocks_unless_entry_is_near_the_signal_close():
    from gemini_tradingagents import rules
    bars = [("2026-11-05", 0, 0, 0, 330.0, 0), ("2026-12-01", 0, 0, 0, 351.19, 0)]
    bt = [{"index": 2, "signal_now": "long", "signal_since": "2026-11-05", "signal_bars": 17}]
    plan = {"decision": "long", "strategy": 2, "entry": 351.19}
    why = rules.signal_age(plan, bt, bars, 7.98)
    assert why and "17 bars old" in why and "wait for a fresh one" in why
    assert rules.signal_age({**plan, "entry": 333.0}, bt, bars, 7.98) is None          # within 0.5 ATR of 330
    assert rules.signal_age(plan, [{**bt[0], "signal_bars": 2}], bars, 7.98) is None   # fresh
    assert rules.signal_age({**plan, "strategy": None}, bt, bars, 7.98) is None


def test_decay_from_walk_forward_windows_and_embargo_for_fixed_rules():
    from gemini_tradingagents import desk, laws
    from tests.test_laws import M, COMMITTEE, TODAY, verdict, status, detail
    v = verdict(strategy=2, backtest_recent_return=None, backtest_older_return=None, embargo_bars=None,
                max_lookback_bars=None, horizon_bars=None)
    fixed = "BACKTEST RESULTS. The rules are fixed: no parameter was fitted to this data. out of sample ends 2026-10-30."
    def go(bt):
        calc = desk.sizing(v, M, 10_000)
        return laws.check(v, calc, M, 10_000, "TEST", today=TODAY, committee_text=COMMITTEE, plan_direction="long",
                          backtest_text=fixed, backtests=bt)
    _, res, _, _ = go([{"index": 2, "wf_returns": [0.041, 0.187, 0.28]}])
    assert status(res, "decay") == "pass" and "recent window +28.00% vs older windows (average) +11.40%" in detail(res, "decay")
    assert status(res, "embargo") == "pass" and "fixed rules" in detail(res, "embargo")
    _, res, _, _ = go([{"index": 2, "wf_returns": [0.20, 0.30, 0.05]}])
    assert status(res, "decay") == "cut"


def test_stop_inside_an_air_pocket_is_warned():
    cells = [G(350, "2026-12-18", 900), G(345, "2026-12-18", 500), G(330, "2026-12-18", 400), G(340, "2026-12-18", 450),
             {"kind": "VEX", "strike": 350, "expiry": "2026-12-18", "value_k": 500}]
    for k in (332.5, 335, 337.5):
        cells.append(G(k, "2026-12-18", 1))
    f = gexmap.features(cells, 351.19, "2026-12-01", 7.98, hold_days=10)
    assert any(p["from"] <= 335.23 <= p["to"] for p in f["air_pockets"])
    r = playbook.read(f, {"vix": {"state": "falling"}}, {"source": "judge", "side": "long", "entry": 351.19, "stop": 335.23,
                                                       "strategy_name": "Uptrend Pullback"})
    assert "stop_in_air_pocket" in r["warning_codes"]
